from fastapi import APIRouter, Depends, Form, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.AppSecurity import get_current_user, get_optional_current_user
from app.db.DatabaseSession import get_db
from app.dto.AuthDTO import (
    LoginRequestDTO,
    LoginResponseDTO,
    McpActiveSessionDTO,
    McpAuthorizeRequestDTO,
    McpAuthorizeResponseDTO,
    McpChallengeInfoDTO,
    McpLogoutResponseDTO,
    UserDTO,
)
from app.dto.BaseDTO import ApiResponse
from app.model.UserModel import User
from app.service.AuthService import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=ApiResponse[LoginResponseDTO], status_code=status.HTTP_200_OK)
async def login(
    dto: LoginRequestDTO,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LoginResponseDTO]:
    """Authenticate internal system user (HR, Interviewer, Admin) and issue signed JWT."""
    service = AuthService(db)
    result = await service.authenticate(dto)
    return ApiResponse(data=result, message=f"Logged in successfully as {result.user.name} ({result.user.role})")


@router.get("/me", response_model=ApiResponse[UserDTO])
async def get_current_user_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserDTO]:
    """Retrieve currently authenticated user profile from active session token."""
    service = AuthService(db)
    profile = await service.get_user_by_id(current_user.nid)
    return ApiResponse(data=profile, message="User profile loaded successfully")


@router.get("/users", response_model=ApiResponse[list[UserDTO]])
async def list_active_users(
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[UserDTO]]:
    """List active system users for demo role switching (HR, Interviewer, Admin)."""
    service = AuthService(db)
    users = await service.list_active_users()
    return ApiResponse(data=users, message="Active users retrieved successfully")


# =============================================================================
# MCP Browser Consent & Session Endpoints
# =============================================================================


@router.get("/mcp/challenge", response_model=ApiResponse[McpChallengeInfoDTO])
async def get_mcp_challenge(
    agent_client: str = Query(default="FastMCP Agent", description="Name of the calling AI Agent"),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[McpChallengeInfoDTO]:
    """Generate a cryptographic in-band challenge token for browser authentication."""
    service = AuthService(db)
    challenge_info = await service.generate_mcp_challenge(agent_client=agent_client)
    return ApiResponse(data=challenge_info, message="MCP challenge generated successfully")


@router.get("/mcp/challenge/inspect", response_model=ApiResponse[McpChallengeInfoDTO])
async def inspect_mcp_challenge(
    challenge: str = Query(..., description="Challenge token string"),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[McpChallengeInfoDTO]:
    """Inspect and validate an MCP challenge without consuming it (used by consent screen)."""
    service = AuthService(db)
    info = await service.inspect_mcp_challenge(challenge)
    return ApiResponse(data=info, message="MCP challenge verified successfully")


@router.get("/mcp/status", response_model=ApiResponse[McpActiveSessionDTO])
async def get_mcp_session_status(
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[McpActiveSessionDTO]:
    """Retrieve current 24-hour MCP server authentication status and role permissions."""
    service = AuthService(db)
    status_info = await service.get_mcp_session_status()
    return ApiResponse(data=status_info, message="MCP session status retrieved")


@router.post("/mcp/authorize", response_model=ApiResponse[McpAuthorizeResponseDTO])
async def authorize_mcp_session(
    dto: McpAuthorizeRequestDTO,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[McpAuthorizeResponseDTO]:
    """Grant 24-hour browser consent for MCP server tools and bind session to PostgreSQL."""
    service = AuthService(db)
    result = await service.authorize_mcp_session(current_user=current_user, dto=dto)
    return ApiResponse(data=result, message=result.message)


@router.post("/mcp/logout", response_model=ApiResponse[McpLogoutResponseDTO])
async def logout_mcp_session(
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[McpLogoutResponseDTO]:
    """Revoke active MCP session across PostgreSQL and in-process cache."""
    service = AuthService(db)
    result = await service.logout_mcp_session()
    return ApiResponse(data=result, message=result.message)


# =============================================================================
# Standard OAuth 2.1 Code Grant with PKCE Endpoints
# =============================================================================


@router.get("/oauth/authorize")
async def oauth_authorize(
    response_type: str = Query(default="code"),
    client_id: str = Query(default="mcp-client"),
    redirect_uri: str = Query(...),
    state: str | None = Query(default=None),
    code_challenge: str | None = Query(default=None),
    code_challenge_method: str | None = Query(default="S256"),
    scope: str | None = Query(default=None),
    current_user: User | None = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """OAuth 2.1 authorization endpoint."""
    if not current_user:
        # Redirect to frontend consent/login page with challenge params
        query_parts = [
            f"client_id={client_id}",
            f"redirect_uri={redirect_uri}",
        ]
        if state:
            query_parts.append(f"state={state}")
        if code_challenge:
            query_parts.append(f"code_challenge={code_challenge}")
        if code_challenge_method:
            query_parts.append(f"code_challenge_method={code_challenge_method}")
        return RedirectResponse(
            url=f"/mcp-authorize?{'&'.join(query_parts)}",
            status_code=status.HTTP_302_FOUND,
        )

    service = AuthService(db)
    code = service.create_oauth_auth_code(
        user=current_user,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        scope=scope,
    )
    separator = "&" if "?" in redirect_uri else "?"
    redirect_target = f"{redirect_uri}{separator}code={code}"
    if state:
        redirect_target += f"&state={state}"
    return RedirectResponse(url=redirect_target, status_code=status.HTTP_302_FOUND)


@router.post("/oauth/token")
async def oauth_token(
    request: Request,
    grant_type: str = Form(default="authorization_code"),
    code: str = Form(...),
    redirect_uri: str = Form(default=""),
    client_id: str = Form(default="mcp-client"),
    code_verifier: str | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
):
    """OAuth 2.1 token exchange endpoint with PKCE verification."""
    service = AuthService(db)
    token_data = await service.exchange_oauth_code(
        code=code,
        code_verifier=code_verifier,
        client_id=client_id,
        redirect_uri=redirect_uri,
    )
    return JSONResponse(content=token_data)

