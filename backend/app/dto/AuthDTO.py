from pydantic import Field

from app.dto.BaseDTO import BaseDTO


class LoginRequestDTO(BaseDTO):
    """Payload for user authentication."""

    username: str = Field(..., description="Username sistem (misal: hr.admin, budi.santoso, admin.it)")
    password: str = Field(..., description="Password akun pengguna")


class UserDTO(BaseDTO):
    """Public profile for system users."""

    id: str
    employee_id: str
    name: str
    username: str
    email: str
    role: str
    department: str | None = None
    position: str | None = None
    timezone: str = "WIB"
    working_hours: str | None = "09:00 - 17:00"
    status: str = "ACTIVE"


class LoginResponseDTO(BaseDTO):
    """Successful authentication response with JWT access token."""

    access_token: str
    token_type: str = "bearer"
    user: UserDTO


class McpPermissionItemDTO(BaseDTO):
    """Static capability item displayed on Canva-style consent card."""

    id: str
    category: str
    label: str
    description: str
    granted: bool = True


class McpActiveSessionDTO(BaseDTO):
    """Active MCP session status."""

    authenticated: bool
    user_id: str | None = None
    name: str | None = None
    username: str | None = None
    email: str | None = None
    role: str | None = None
    expires_at: int | None = None
    expires_in_seconds: int | None = None
    permissions: list[McpPermissionItemDTO] = Field(default_factory=list)


class McpChallengeInfoDTO(BaseDTO):
    """Challenge payload returned to frontend/client for verification."""

    challenge: str
    agent_client: str = "FastMCP Agent"
    issued_at: int
    expires_at: int
    ttl_seconds: int
    authorization_url: str
    current_session: McpActiveSessionDTO | None = None


class McpAuthorizeRequestDTO(BaseDTO):
    """User consent confirmation payload."""

    challenge: str
    target_role: str | None = None


class McpAuthorizeResponseDTO(BaseDTO):
    """Consent grant confirmation."""

    success: bool
    message: str
    user_id: str
    username: str
    role: str
    expires_at: int
    granted_permissions: list[McpPermissionItemDTO] = Field(default_factory=list)


class McpLogoutResponseDTO(BaseDTO):
    """Session invalidation confirmation."""

    success: bool
    message: str

