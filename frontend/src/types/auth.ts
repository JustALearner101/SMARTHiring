export type UserRole = "HR" | "ADMIN" | "INTERVIEWER";

export interface UserProfile {
  id: string;
  employee_id: string;
  name: string;
  username: string;
  email: string;
  role: UserRole;
  department?: string | null;
  position?: string | null;
  timezone?: string;
  working_hours?: string | null;
  status?: string;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: UserProfile;
}

export interface McpPermissionItem {
  id: string;
  category: string;
  label: string;
  description: string;
  granted: boolean;
}

export interface McpActiveSession {
  authenticated: boolean;
  user_id?: string | null;
  name?: string | null;
  username?: string | null;
  email?: string | null;
  role?: string | null;
  expires_at?: number | null;
  expires_in_seconds?: number | null;
  permissions: McpPermissionItem[];
}

export interface McpChallengeInfo {
  challenge: string;
  agent_client: string;
  issued_at: number;
  expires_at: number;
  ttl_seconds: number;
  authorization_url: string;
  current_session?: McpActiveSession | null;
}

export interface McpAuthorizeRequest {
  challenge: string;
  target_role?: string | null;
}

export interface McpAuthorizeResponse {
  success: boolean;
  message: string;
  user_id: string;
  username: string;
  role: string;
  expires_at: number;
  granted_permissions: McpPermissionItem[];
}

export interface McpLogoutResponse {
  success: boolean;
  message: string;
}
