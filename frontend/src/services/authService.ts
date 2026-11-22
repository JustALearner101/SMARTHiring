import { API_ENDPOINTS } from "@/constants";
import type {
  LoginRequest,
  LoginResponse,
  McpActiveSession,
  McpAuthorizeRequest,
  McpAuthorizeResponse,
  McpChallengeInfo,
  McpLogoutResponse,
  UserProfile,
} from "@/types/auth";
import { buildQuery, jsonPost, request } from "./base";

export const authService = {
  /**
   * Authenticate system user and receive JWT access token.
   */
  async login(payload: LoginRequest): Promise<LoginResponse> {
    return request<LoginResponse>(API_ENDPOINTS.AUTH_LOGIN, jsonPost(payload));
  },

  /**
   * Get currently authenticated user profile.
   */
  async getMe(): Promise<UserProfile> {
    return request<UserProfile>(API_ENDPOINTS.AUTH_ME);
  },

  /**
   * List available demo users (HR, Interviewer, Auditor) for rapid role switching.
   */
  async listDemoUsers(): Promise<UserProfile[]> {
    return request<UserProfile[]>(API_ENDPOINTS.AUTH_USERS);
  },

  /**
   * Generate a fresh challenge for MCP browser authorization.
   */
  async getMcpChallenge(agentClient: string = "FastMCP Agent"): Promise<McpChallengeInfo> {
    const qs = buildQuery({ agent_client: agentClient });
    return request<McpChallengeInfo>(`${API_ENDPOINTS.AUTH_MCP_CHALLENGE}${qs}`);
  },

  /**
   * Inspect and validate an MCP challenge token.
   */
  async inspectMcpChallenge(challenge: string): Promise<McpChallengeInfo> {
    const qs = buildQuery({ challenge });
    return request<McpChallengeInfo>(`${API_ENDPOINTS.AUTH_MCP_CHALLENGE_INSPECT}${qs}`);
  },

  /**
   * Retrieve current 24-hour MCP session status and permissions.
   */
  async getMcpStatus(): Promise<McpActiveSession> {
    return request<McpActiveSession>(API_ENDPOINTS.AUTH_MCP_STATUS);
  },

  /**
   * Authorize MCP session for the current user and target role.
   */
  async authorizeMcpSession(payload: McpAuthorizeRequest): Promise<McpAuthorizeResponse> {
    return request<McpAuthorizeResponse>(API_ENDPOINTS.AUTH_MCP_AUTHORIZE, jsonPost(payload));
  },

  /**
   * Invalidate and logout active MCP session.
   */
  async logoutMcpSession(): Promise<McpLogoutResponse> {
    return request<McpLogoutResponse>(API_ENDPOINTS.AUTH_MCP_LOGOUT, jsonPost({}));
  },
};

