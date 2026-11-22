import base64
import hashlib
import hmac
import secrets
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.AppConfig import Settings
from app.core.AppSecurity import create_access_token, verify_password
from app.dto.AuthDTO import (
    LoginRequestDTO,
    LoginResponseDTO,
    McpActiveSessionDTO,
    McpAuthorizeRequestDTO,
    McpAuthorizeResponseDTO,
    McpChallengeInfoDTO,
    McpLogoutResponseDTO,
    McpPermissionItemDTO,
    UserDTO,
)
from app.exception.CustomException import (
    BadRequestException,
    NotFoundException,
    UnauthorizedException,
)
from app.mcp.McpAuthGuard import (
    MCP_CHALLENGE_TTL_SECONDS,
    MCP_SESSION_TTL_SECONDS,
    MCP_TOKEN_PREFIX,
    ROLE_PERMISSIONS_MANIFEST,
    format_mcp_session_marker,
    invalidate_mcp_session_cache,
    is_challenge_jti_used,
    issue_mcp_challenge_token,
    mark_challenge_jti_used,
    parse_mcp_session_marker,
    verify_mcp_challenge_token,
)
from app.model.UserModel import User
from app.repository.UserRepository import UserRepository


class AuthService:
    """Business logic service for authentication and user sessions."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)

    @staticmethod
    def _to_user_dto(user: User) -> UserDTO:
        return UserDTO(
            id=str(user.nid),
            employee_id=user.vuserid,
            name=user.vname,
            username=user.vusername,
            email=user.vemail,
            role=user.vrole,
            department=user.vdepartment,
            position=user.vposition,
            timezone=user.vtimezone,
            working_hours=user.vworking_hours,
            status=user.vstatus,
        )

    async def authenticate(self, dto: LoginRequestDTO) -> LoginResponseDTO:
        user = await self.user_repo.get_by_username(dto.username.strip())
        if not user:
            raise UnauthorizedException("Invalid username or password")

        if not verify_password(dto.password, user.vpassword_hash):
            raise UnauthorizedException("Invalid username or password")

        if user.vstatus != "ACTIVE":
            raise UnauthorizedException("User account is inactive")

        extra_claims = {
            "username": user.vusername,
            "role": user.vrole,
            "name": user.vname,
            "email": user.vemail,
        }
        token = create_access_token(subject=str(user.nid), extra_claims=extra_claims)

        return LoginResponseDTO(
            access_token=token,
            token_type="bearer",
            user=self._to_user_dto(user),
        )

    async def get_user_by_id(self, user_id: str | int) -> UserDTO:
        user = await self.user_repo.get_by_id(user_id)
        if not user:
            raise NotFoundException("User not found")
        return self._to_user_dto(user)

    async def list_active_users(self) -> list[UserDTO]:
        users = await self.user_repo.list_active_users()
        return [self._to_user_dto(u) for u in users]

    # =========================================================================
    # MCP Browser Consent & Session Management
    # =========================================================================

    def _get_permissions_for_role(self, role: str | None) -> list[McpPermissionItemDTO]:
        """Convert static capability manifest into McpPermissionItemDTO list."""
        if not role:
            return []
        items = ROLE_PERMISSIONS_MANIFEST.get(role.upper(), [])
        return [
            McpPermissionItemDTO(
                id=item.get("code") or item.get("id") or "perm",
                category=item.get("category", "General"),
                label=item["label"],
                description=item["description"],
                granted=item.get("allowed", item.get("granted", True)),
            )
            for item in items
        ]

    async def get_mcp_session_status(self) -> McpActiveSessionDTO:
        """Resolve active 24-hour MCP session from PostgreSQL tblm_user."""
        stmt = (
            select(User)
            .where(
                User.vuser_token.like(f"{MCP_TOKEN_PREFIX}%"),
                User.vstatus == "ACTIVE",
            )
            .order_by(User.dmodi.desc())
            .limit(1)
        )
        user = (await self.session.execute(stmt)).scalars().first()
        if not user or not user.vuser_token:
            return McpActiveSessionDTO(authenticated=False)

        parsed = parse_mcp_session_marker(user.vuser_token)
        if not parsed:
            return McpActiveSessionDTO(authenticated=False)

        _iat, exp, _ = parsed
        now = int(time.time())
        if now >= exp:
            user.vuser_token = None
            await self.session.commit()
            invalidate_mcp_session_cache()
            return McpActiveSessionDTO(authenticated=False)

        permissions = self._get_permissions_for_role(user.vrole)
        return McpActiveSessionDTO(
            authenticated=True,
            user_id=str(user.nid),
            name=user.vname,
            username=user.vusername,
            email=user.vemail,
            role=user.vrole,
            expires_at=exp,
            expires_in_seconds=max(0, exp - now),
            permissions=permissions,
        )

    async def generate_mcp_challenge(
        self, agent_client: str = "FastMCP Agent"
    ) -> McpChallengeInfoDTO:
        """Issue a fresh, cryptographically signed challenge token for browser authentication."""
        token_info = issue_mcp_challenge_token(
            ttl_seconds=MCP_CHALLENGE_TTL_SECONDS,
            agent_client=agent_client,
        )
        current_session = await self.get_mcp_session_status()
        return McpChallengeInfoDTO(
            challenge=token_info["challenge"],
            agent_client=agent_client,
            issued_at=token_info["issued_at"],
            expires_at=token_info["expires_at"],
            ttl_seconds=token_info["ttl_seconds"],
            authorization_url=token_info["authorization_url"],
            current_session=current_session,
        )

    async def inspect_mcp_challenge(self, challenge: str) -> McpChallengeInfoDTO:
        """Inspect and validate a challenge token string without consuming it."""
        try:
            payload = verify_mcp_challenge_token(challenge)
        except Exception as e:
            raise BadRequestException(f"Invalid or expired MCP challenge token: {e}") from e

        if not payload:
            raise BadRequestException("Invalid or expired MCP challenge token")

        jti = payload.get("jti")
        if not jti or is_challenge_jti_used(jti):
            raise BadRequestException("Challenge token has already been consumed")

        current_session = await self.get_mcp_session_status()
        issued_at = int(payload.get("iat", time.time()))
        expires_at = int(payload.get("exp", time.time() + MCP_CHALLENGE_TTL_SECONDS))

        return McpChallengeInfoDTO(
            challenge=challenge,
            agent_client=payload.get("agent_client", "FastMCP Agent"),
            issued_at=issued_at,
            expires_at=expires_at,
            ttl_seconds=max(0, expires_at - int(time.time())),
            authorization_url=f"/mcp-authorize?challenge={challenge}",
            current_session=current_session,
        )

    async def authorize_mcp_session(
        self, current_user: User, dto: McpAuthorizeRequestDTO
    ) -> McpAuthorizeResponseDTO:
        """Grant 24-hour browser consent for the MCP server and bind session in tblm_user."""
        try:
            payload = verify_mcp_challenge_token(dto.challenge)
        except Exception as e:
            raise BadRequestException(f"Invalid or expired MCP challenge token: {e}") from e

        if not payload:
            raise BadRequestException("Invalid or expired MCP challenge token")

        jti = payload.get("jti")
        if not jti or is_challenge_jti_used(jti):
            raise BadRequestException("Challenge token has already been consumed")

        # Mark challenge as consumed to prevent replay attacks
        mark_challenge_jti_used(jti)

        target_user = current_user
        # Allow target role switching (e.g. 1-click role demo accounts or Admin role delegation)
        if dto.target_role and dto.target_role.upper() != current_user.vrole.upper():
            req_role = dto.target_role.upper()
            if req_role == "CANDIDATE":
                raise BadRequestException("Candidate accounts are not permitted to access MCP")
            if req_role not in ROLE_PERMISSIONS_MANIFEST:
                raise BadRequestException(f"Unsupported role: {dto.target_role}")

            # Find matching active user with the requested role
            stmt = select(User).where(User.vrole == req_role, User.vstatus == "ACTIVE").limit(1)
            found_user = (await self.session.execute(stmt)).scalars().first()
            if found_user:
                target_user = found_user

        if target_user.vrole.upper() == "CANDIDATE":
            raise BadRequestException("Candidate accounts are not permitted to access MCP")

        # Invalidate any existing active MCP sessions across the system
        await self.session.execute(
            text("UPDATE tblm_user SET vuser_token = NULL WHERE vuser_token LIKE :pfx"),
            {"pfx": f"{MCP_TOKEN_PREFIX}%"},
        )

        now = int(time.time())
        exp = now + MCP_SESSION_TTL_SECONDS
        session_jti = secrets.token_hex(16)
        marker = format_mcp_session_marker(now, exp, session_jti)

        target_user.vuser_token = marker
        await self.session.commit()
        invalidate_mcp_session_cache()

        permissions = self._get_permissions_for_role(target_user.vrole)
        return McpAuthorizeResponseDTO(
            success=True,
            message=f"MCP session authorized successfully for {target_user.vname} ({target_user.vrole})",
            user_id=str(target_user.nid),
            username=target_user.vusername,
            role=target_user.vrole,
            expires_at=exp,
            granted_permissions=permissions,
        )

    async def logout_mcp_session(self) -> McpLogoutResponseDTO:
        """Invalidate active MCP session in PostgreSQL tblm_user and in-process cache."""
        await self.session.execute(
            text("UPDATE tblm_user SET vuser_token = NULL WHERE vuser_token LIKE :pfx"),
            {"pfx": f"{MCP_TOKEN_PREFIX}%"},
        )
        await self.session.commit()
        invalidate_mcp_session_cache()

        return McpLogoutResponseDTO(
            success=True,
            message="Active MCP session logged out successfully",
        )

    # =========================================================================
    # Standard OAuth 2.1 Code Grant with PKCE Support
    # =========================================================================

    def create_oauth_auth_code(
        self,
        user: User,
        client_id: str,
        redirect_uri: str,
        code_challenge: str | None = None,
        code_challenge_method: str | None = "S256",
        scope: str | None = None,
    ) -> str:
        """Generate a tamper-proof signed authorization code valid for 5 minutes."""
        code_jti = secrets.token_hex(16)
        now = int(time.time())
        exp = now + 300  # 5 minutes validity
        raw_payload = (
            f"{code_jti}:{user.nid}:{client_id}:{redirect_uri}:"
            f"{code_challenge or ''}:{code_challenge_method or ''}:{exp}"
        )
        sig = hmac.new(
            Settings().SECRET_KEY.encode("utf-8"),
            raw_payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        encoded = base64.urlsafe_b64encode(f"{raw_payload}:{sig}".encode()).decode("utf-8")
        return encoded

    async def exchange_oauth_code(
        self,
        code: str,
        code_verifier: str | None,
        client_id: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        """Exchange OAuth authorization code with PKCE verification for 24h MCP token."""
        try:
            decoded = base64.urlsafe_b64decode(code.encode("utf-8")).decode("utf-8")
            parts = decoded.split(":")
            if len(parts) != 8:
                raise BadRequestException("Malformed authorization code")
            (
                code_jti,
                user_nid_str,
                c_client_id,
                c_redirect_uri,
                code_challenge,
                code_challenge_method,
                exp_str,
                sig,
            ) = parts
        except Exception:
            raise BadRequestException("Invalid authorization code format")

        raw_payload = (
            f"{code_jti}:{user_nid_str}:{c_client_id}:{c_redirect_uri}:"
            f"{code_challenge}:{code_challenge_method}:{exp_str}"
        )
        expected_sig = hmac.new(
            Settings().SECRET_KEY.encode("utf-8"),
            raw_payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise BadRequestException("Tampered authorization code")

        now = int(time.time())
        if now > int(exp_str):
            raise BadRequestException("Authorization code has expired")

        if is_challenge_jti_used(code_jti):
            raise BadRequestException("Authorization code has already been consumed")
        mark_challenge_jti_used(code_jti)

        if code_challenge:
            if not code_verifier:
                raise BadRequestException("Missing code_verifier for PKCE challenge")
            if code_challenge_method == "S256":
                digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
                computed = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
                if not hmac.compare_digest(computed, code_challenge.rstrip("=")):
                    raise BadRequestException("Invalid PKCE code_verifier")
            elif code_challenge_method == "plain":
                if not hmac.compare_digest(code_verifier, code_challenge):
                    raise BadRequestException("Invalid PKCE code_verifier")

        user = await self.user_repo.get_by_id(int(user_nid_str))
        if not user or user.vstatus != "ACTIVE":
            raise UnauthorizedException("Authorized user account is inactive or not found")

        # Bind 24-hour session marker
        exp_mcp = now + MCP_SESSION_TTL_SECONDS
        session_jti = secrets.token_hex(16)
        marker = format_mcp_session_marker(now, exp_mcp, session_jti)

        await self.session.execute(
            text("UPDATE tblm_user SET vuser_token = NULL WHERE vuser_token LIKE :pfx"),
            {"pfx": f"{MCP_TOKEN_PREFIX}%"},
        )
        user.vuser_token = marker
        await self.session.commit()
        invalidate_mcp_session_cache()

        extra_claims = {
            "username": user.vusername,
            "role": user.vrole,
            "name": user.vname,
            "email": user.vemail,
        }
        access_token = create_access_token(
            subject=str(user.nid),
            expires_delta=timedelta(seconds=MCP_SESSION_TTL_SECONDS),
            extra_claims=extra_claims,
        )

        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": MCP_SESSION_TTL_SECONDS,
            "scope": user.vrole.lower(),
        }

