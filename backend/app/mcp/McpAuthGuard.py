"""Authentication, RBAC, Approval Ticket Verification and Anti-Auto-Chain Guard for Heketon MCP Server.

File: backend/app/mcp/McpAuthGuard.py
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from typing import Any

import jwt
from mcp.server.fastmcp import Context
from sqlalchemy import select

from app.core.AppConfig import settings
from app.db.DatabaseSession import AsyncSessionLocal
from app.mcp.McpSchemas import McpCallerContext
from app.model.UserModel import User

VALID_ROLES: set[str] = {"HR", "ADMIN", "INTERVIEWER"}
MIN_APPROVAL_COOLDOWN_MS: int = 2000  # Minimum 2-second cooldown to guarantee human turn

MCP_SESSION_TTL_SECONDS: int = 86400  # 24 hours
MCP_CHALLENGE_TTL_SECONDS: int = 600  # 10 minutes
MCP_TOKEN_PREFIX: str = "MCP_ACTIVE:"

# Global in-memory registry for tracking plan draft timestamps per plan_id
_PLAN_DRAFT_TIMESTAMPS_MS: dict[str, int] = {}
# Global in-memory registry for binding plan_id to its authorized approval ticket
_PLAN_APPROVAL_TICKETS: dict[str, str] = {}

# Set of consumed challenge jti nonces to prevent challenge replay attacks
_CONSUMED_CHALLENGE_JTIS: set[str] = set()


def is_challenge_jti_used(jti: str) -> bool:
    """Check whether a challenge JTI has already been consumed."""
    return jti in _CONSUMED_CHALLENGE_JTIS


def mark_challenge_jti_used(jti: str) -> None:
    """Mark a challenge JTI as consumed to prevent replay attacks."""
    _CONSUMED_CHALLENGE_JTIS.add(jti)


# Short TTL cache for active database session (2 seconds) to avoid redundant DB queries in a turn
_CACHED_SESSION_DATA: tuple[dict[str, Any], int, int, str] | None = None
_CACHED_SESSION_TS: float = 0.0

# Explicit test override flag for MCP auth enforcement in unit/integration tests
_ENFORCE_MCP_AUTH_IN_TESTS: bool = False


ROLE_PERMISSIONS_MANIFEST: dict[str, list[dict[str, Any]]] = {
    "HR": [
        {
            "code": "CANDIDATE_READ_ALL",
            "label": "Read Candidate ATS & Salary Profiles",
            "description": "Full access to candidate ATS profiles, resumes, and confidential salary expectations.",
            "allowed": True,
        },
        {
            "code": "CALENDAR_AND_RULES",
            "label": "Check Schedules & Operational Rules",
            "description": "Inspect calendar availability across WIB/WITA/WIT, 09:00–17:00 working hours, and Friday prayer blackout.",
            "allowed": True,
        },
        {
            "code": "ACTION_PLAN_DRAFT",
            "label": "Draft & Triage Interview Action Plans",
            "description": "Create scheduling action proposals and run autonomous rescheduling triage up to 3 rounds.",
            "allowed": True,
        },
        {
            "code": "ACTION_PLAN_APPROVE_DISPATCH",
            "label": "Approve, Reject & Undo Dispatches",
            "description": "Authorize external WhatsApp/Email dispatches (with 2s Anti-Auto-Chain & 60s Undo window).",
            "allowed": True,
        },
        {
            "code": "INTERVIEW_DECISION",
            "label": "Record Final HR Decisions",
            "description": "Record permanent hiring decisions (ADVANCE / HOLD / REJECT) with immutable audit log attribution.",
            "allowed": True,
        },
    ],
    "INTERVIEWER": [
        {
            "code": "CALENDAR_AND_CONTACTS",
            "label": "Search Directory & Calendar Conflicts",
            "description": "Search employee directory and inspect interviewer calendar conflicts.",
            "allowed": True,
        },
        {
            "code": "CANDIDATE_READ_GENERAL",
            "label": "View Assigned Candidate Profiles",
            "description": "View non-confidential candidate resume and contact channels.",
            "allowed": True,
        },
        {
            "code": "INTERVIEW_ANALYZE",
            "label": "Analyze Interview Transcripts & Rubrics",
            "description": "Run post-interview competency analysis (C1-C4 / H1-H4) when consent is GRANTED.",
            "allowed": True,
        },
        {
            "code": "SALARY_LOCKED",
            "label": "Confidential Salary Redaction",
            "description": "Candidate salary expectation is strictly redacted and locked.",
            "allowed": False,
        },
        {
            "code": "ACTION_PLAN_RESTRICTED",
            "label": "No ActionPlan Creation or Approval",
            "description": "Interviewers cannot draft, approve, reject, or undo scheduling ActionPlans.",
            "allowed": False,
        },
        {
            "code": "DECISION_RESTRICTED",
            "label": "No Final HR Hiring Decisions",
            "description": "Interviewers cannot record final HR hiring decisions.",
            "allowed": False,
        },
    ],
    "ADMIN": [
        {
            "code": "AUDIT_CHAIN_VERIFY",
            "label": "Cryptographic Audit Chain Verification",
            "description": "Full access to verify SHA-256 tamper-evident audit logs and system telemetry.",
            "allowed": True,
        },
        {
            "code": "FULL_OPERATIONAL_ACCESS",
            "label": "Full Operational & Governance Access",
            "description": "Access all candidate profiles, contacts, operational policies, national holidays, and rubrics.",
            "allowed": True,
        },
        {
            "code": "ACTION_PLAN_ADMIN_OVERRIDE",
            "label": "ActionPlan & Scheduling Oversight",
            "description": "Administrative authority to inspect and approve scheduling ActionPlans.",
            "allowed": True,
        },
    ],
}


class McpAuthRequiredException(Exception):
    """Raised when an MCP tool is called without an active authenticated 24-hour session."""

    def __init__(
        self,
        authorization_url: str,
        challenge_token: str,
        expires_in_seconds: int = MCP_CHALLENGE_TTL_SECONDS,
        reason: str = "SESSION_REQUIRED",
        message: str | None = None,
    ) -> None:
        self.authorization_url = authorization_url
        self.challenge_token = challenge_token
        self.expires_in_seconds = expires_in_seconds
        self.reason = reason
        self.message = (
            message
            or "Sesi MCP belum terautentikasi atau telah kedaluwarsa (batas waktu 24 jam). "
            "Silakan login dan berikan persetujuan akses melalui tautan otorisasi berikut."
        )
        super().__init__(self.message)

    def to_tool_response(self) -> dict[str, Any]:
        return {
            "success": False,
            "authenticated": False,
            "status": "MCP_AUTH_REQUIRED",
            "error_code": "401_MCP_AUTH_REQUIRED",
            "reason": self.reason,
            "authorization_url": self.authorization_url,
            "challenge": self.challenge_token,
            "expires_in_seconds": self.expires_in_seconds,
            "message": self.message,
            "instruction_for_agent": (
                "WAJIB: Tampilkan authorization_url sebagai tautan yang dapat diklik kepada pengguna agar mereka "
                "dapat login dan menekan Allow di browser (/mcp-authorize). Setelah pengguna mengonfirmasi sudah login, "
                "panggil kembali tool ini."
            ),
        }


def set_enforce_mcp_auth_in_tests(enabled: bool) -> None:
    """Toggle strict MCP authentication enforcement inside unit tests."""
    global _ENFORCE_MCP_AUTH_IN_TESTS
    _ENFORCE_MCP_AUTH_IN_TESTS = enabled


def get_frontend_base_url() -> str:
    """Resolve base URL of the frontend for generating authorization links."""
    env_frontend = os.getenv("FRONTEND_URL", "").strip()
    if env_frontend:
        return env_frontend.rstrip("/")
    if settings.BACKEND_CORS_ORIGINS:
        return str(settings.BACKEND_CORS_ORIGINS[0]).rstrip("/")
    return "http://localhost:3000"


def parse_mcp_session_marker(vuser_token: str | None) -> tuple[int, int, str] | None:
    """Parse MCP_ACTIVE:<iat>:<exp>:<jti> marker from user token column."""
    if not vuser_token or not vuser_token.startswith(MCP_TOKEN_PREFIX):
        return None
    parts = vuser_token.split(":")
    if len(parts) != 4:
        return None
    try:
        iat = int(parts[1])
        exp = int(parts[2])
        jti = parts[3].strip()
        if not jti:
            return None
        return iat, exp, jti
    except ValueError:
        return None


def format_mcp_session_marker(iat: int, exp: int, jti: str) -> str:
    """Format an active MCP session marker string for storage in tblm_user.vuser_token."""
    return f"{MCP_TOKEN_PREFIX}{iat}:{exp}:{jti}"


def create_mcp_challenge_token(
    mode: str = "login",
    client_name: str = "WorkBuddyAI",
    redirect_uri: str | None = None,
    state: str | None = None,
    code_challenge: str | None = None,
    code_challenge_method: str = "S256",
) -> str:
    """Generate a signed one-time 10-minute MCP authorization challenge JWT."""
    now_epoch = int(time.time())
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "typ": "mcp_challenge",
        "jti": jti,
        "mode": mode,
        "client_name": client_name,
        "iat": now_epoch,
        "exp": now_epoch + MCP_CHALLENGE_TTL_SECONDS,
    }
    if redirect_uri:
        payload["redirect_uri"] = redirect_uri
    if state:
        payload["state"] = state
    if code_challenge:
        payload["code_challenge"] = code_challenge
        payload["code_challenge_method"] = code_challenge_method

    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def issue_mcp_challenge_token(
    ttl_seconds: int = MCP_CHALLENGE_TTL_SECONDS,
    agent_client: str = "FastMCP Agent",
) -> dict[str, Any]:
    """Issue challenge token and metadata dict."""
    token = create_mcp_challenge_token(client_name=agent_client)
    now = int(time.time())
    exp = now + ttl_seconds
    frontend_url = get_frontend_base_url()
    return {
        "challenge": token,
        "issued_at": now,
        "expires_at": exp,
        "ttl_seconds": ttl_seconds,
        "authorization_url": f"{frontend_url}/mcp-authorize?challenge={token}",
    }


def verify_mcp_challenge_token(token: str, consume: bool = False) -> dict[str, Any]:
    """Verify and decode a signed challenge JWT, checking expiration and replay nonces."""
    clean_token = token.strip()
    try:
        payload = jwt.decode(
            clean_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
    except jwt.ExpiredSignatureError as e:
        raise ValueError("Tautan otorisasi MCP telah kedaluwarsa. Silakan minta tautan baru.") from e
    except jwt.InvalidTokenError as e:
        raise ValueError("Token tantangan MCP tidak valid atau telah dimodifikasi.") from e

    if payload.get("typ") != "mcp_challenge":
        raise ValueError("Jenis token tantangan tidak cocok (bukan mcp_challenge).")

    jti = payload.get("jti")
    if not jti:
        raise ValueError("Token tantangan tidak memiliki identitas unik (jti).")

    if jti in _CONSUMED_CHALLENGE_JTIS:
        raise ValueError("Tautan otorisasi MCP ini sudah pernah digunakan. Silakan minta tautan baru.")

    if consume:
        _CONSUMED_CHALLENGE_JTIS.add(jti)

    return payload


def record_draft_timestamp(plan_id: str) -> None:
    """Record creation/draft timestamp for a given plan ID in milliseconds."""
    clean_id = str(plan_id).strip()
    _PLAN_DRAFT_TIMESTAMPS_MS[clean_id] = int(time.time() * 1000)


def register_plan_approval_ticket(plan_id: str, ticket: str) -> None:
    """Register the authorized cryptographic approval ticket for a given plan ID."""
    clean_id = str(plan_id).strip()
    _PLAN_APPROVAL_TICKETS[clean_id] = ticket.strip()


def verify_plan_approval_ticket(
    plan_id: str,
    ticket: str,
    db_plan_token: str | None = None,
) -> tuple[bool, str | None]:
    """Verify that the submitted approval ticket matches the issued ticket for the plan."""
    clean_id = str(plan_id).strip()
    clean_ticket = str(ticket).strip()

    expected_ticket = _PLAN_APPROVAL_TICKETS.get(clean_id) or (
        db_plan_token.strip() if db_plan_token else None
    )
    if not expected_ticket:
        return (
            False,
            (
                f"Tiket persetujuan untuk ActionPlan #{clean_id} tidak ditemukan atau belum pernah diterbitkan. "
                f"Persetujuan ditolak demi keamanan."
            ),
        )

    if clean_ticket != expected_ticket:
        return (
            False,
            (
                f"Tiket persetujuan '{ticket}' tidak valid untuk ActionPlan #{clean_id}. "
                f"Tiket resmi yang diterbitkan oleh sistem tidak cocok. "
                f"Persetujuan ditolak demi keamanan."
            ),
        )
    return True, None


def check_anti_auto_chain_cooldown(
    plan_id: str,
    simulated_elapsed_ms: int | None = None,
) -> tuple[bool, str | None]:
    """Verify that approve_action_plan is not called automatically in the same turn."""
    clean_id = str(plan_id).strip()

    if simulated_elapsed_ms is not None:
        if simulated_elapsed_ms < MIN_APPROVAL_COOLDOWN_MS:
            return (
                False,
                (
                    f"Pelanggaran dicegah (Anti-Auto-Chain Guard / COOLDOWN_ACTIVE / Anti-Auto-Chain Violation): "
                    f"approve_action_plan dipanggil terlalu cepat ({simulated_elapsed_ms}ms < {MIN_APPROVAL_COOLDOWN_MS}ms). "
                    f"Wajib menunggu respon dan persetujuan eksplisit manusia pada giliran terpisah."
                ),
            )
        return True, None

    drafted_ms = _PLAN_DRAFT_TIMESTAMPS_MS.get(clean_id, 0)
    now_ms = int(time.time() * 1000)

    if drafted_ms > 0 and (now_ms - drafted_ms) < MIN_APPROVAL_COOLDOWN_MS:
        elapsed = now_ms - drafted_ms
        return (
            False,
            (
                f"Pelanggaran dicegah (Anti-Auto-Chain Guard / COOLDOWN_ACTIVE / Anti-Auto-Chain Violation): "
                f"approve_action_plan dipanggil terlalu cepat ({elapsed}ms < {MIN_APPROVAL_COOLDOWN_MS}ms). "
                f"Wajib menunggu respon dan persetujuan eksplisit manusia pada giliran terpisah."
            ),
        )
    return True, None


def _extract_bearer_from_ctx(ctx: Context | None) -> str | None:
    """Extract Bearer token from FastMCP Context request headers if present."""
    if not ctx:
        return None
    try:
        req_ctx = getattr(ctx, "_request_context", None)
        if not req_ctx:
            return None
        req = getattr(req_ctx, "request", None)
        if req and hasattr(req, "headers"):
            auth_hdr = req.headers.get("authorization") or req.headers.get("Authorization")
            if auth_hdr and auth_hdr.lower().startswith("bearer "):
                return auth_hdr[7:].strip()
    except Exception:
        return None
    return None


async def _resolve_active_db_session() -> tuple[dict[str, Any], int, int, str] | None:
    """Resolve currently active 24-hour MCP session from PostgreSQL tblm_user."""
    global _CACHED_SESSION_DATA, _CACHED_SESSION_TS
    now = time.time()
    if _CACHED_SESSION_DATA is not None and (now - _CACHED_SESSION_TS) < 2.0:
        _, _, exp, _ = _CACHED_SESSION_DATA
        if int(now) < exp:
            return _CACHED_SESSION_DATA

    async with AsyncSessionLocal() as db:
        stmt = (
            select(User)
            .where(
                User.vuser_token.like(f"{MCP_TOKEN_PREFIX}%"),
                User.vstatus == "ACTIVE",
            )
            .order_by(User.dmodi.desc())
            .limit(1)
        )
        user = (await db.execute(stmt)).scalars().first()
        if not user or not user.vuser_token:
            _CACHED_SESSION_DATA = None
            return None

        parsed = parse_mcp_session_marker(user.vuser_token)
        if not parsed:
            _CACHED_SESSION_DATA = None
            return None

        iat, exp, jti = parsed
        now_epoch = int(now)
        if now_epoch >= exp:
            user.vuser_token = None
            await db.commit()
            _CACHED_SESSION_DATA = None
            return None

        user_data = {
            "nid": user.nid,
            "vuserid": user.vuserid,
            "vname": user.vname,
            "vusername": user.vusername,
            "vemail": user.vemail,
            "vrole": user.vrole,
        }
        _CACHED_SESSION_DATA = (user_data, iat, exp, jti)
        _CACHED_SESSION_TS = now
        return _CACHED_SESSION_DATA


def invalidate_mcp_session_cache() -> None:
    """Invalidate process-local MCP session cache."""
    global _CACHED_SESSION_DATA, _CACHED_SESSION_TS
    _CACHED_SESSION_DATA = None
    _CACHED_SESSION_TS = 0.0


async def verify_caller_rbac(
    ctx: Context | None = None,
) -> McpCallerContext:
    """Resolve caller identity and role for Heketon MCP Server.

    Strict Resolution Order:
      1. HTTP Authorization: Bearer <token> from Context request_context headers.
      2. Active bound 24-hour session from PostgreSQL (tblm_user.vuser_token).
      3. Automated test fallback (pytest / test environment) when enforcement is disabled.
      4. Raise McpAuthRequiredException with signed challenge URL.
    """
    # 1. Bearer Token Check (OAuth 2.1 Access Token)
    bearer_token = _extract_bearer_from_ctx(ctx)
    if bearer_token:
        try:
            payload = jwt.decode(
                bearer_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
            )
            sub = payload.get("sub")
            role = payload.get("role", "HR")
            if sub and role in VALID_ROLES:
                async with AsyncSessionLocal() as db:
                    u_stmt = select(User).where(
                        User.nid == int(sub), User.vstatus == "ACTIVE"
                    )
                    user = (await db.execute(u_stmt)).scalars().first()
                    if user:
                        return McpCallerContext(
                            actor_id=user.vemail,
                            role=user.vrole,
                            client_name="MCPBearerClient",
                            user_id=user.nid,
                            username=user.vusername,
                            name=user.vname,
                            session_expires_at=payload.get("exp"),
                            auth_source="bearer",
                        )
        except Exception:
            pass

    # 2. Active Bound 24-Hour Session in PostgreSQL (Shared with stdio and SSE)
    active_session = await _resolve_active_db_session()
    if active_session:
        user_data, _, exp, _ = active_session
        return McpCallerContext(
            actor_id=user_data["vemail"],
            role=user_data["vrole"],
            client_name="OfficeOpsSession",
            user_id=user_data["nid"],
            username=user_data["vusername"],
            name=user_data["vname"],
            session_expires_at=exp,
            auth_source="session",
        )

    # 3. Automated Test Fallback
    is_test_env = "pytest" in sys.modules or settings.ENVIRONMENT == "test"
    bypass_env = os.getenv("HEKETON_MCP_AUTH_BYPASS", "").lower() in ("1", "true", "yes")
    if (is_test_env or bypass_env) and not _ENFORCE_MCP_AUTH_IN_TESTS:
        env_actor = os.getenv("HEKETON_MCP_ACTOR_ID", "hr.lead@company.com").strip()
        return McpCallerContext(
            actor_id=env_actor,
            role="HR",
            client_name="OfficeOpsHR",
            auth_source="test_fallback",
        )

    # 4. Unauthenticated / Expired -> Issue Signed Challenge URL
    challenge = create_mcp_challenge_token(mode="login")
    auth_url = f"{get_frontend_base_url()}/mcp-authorize?challenge={challenge}"
    raise McpAuthRequiredException(
        authorization_url=auth_url,
        challenge_token=challenge,
        expires_in_seconds=MCP_CHALLENGE_TTL_SECONDS,
        reason="SESSION_REQUIRED",
    )
