# Browser-Based MCP Authentication and Role-Scoped Consent Flow

* **Author:** Akhtar Jaffan Ramadhan
* **Date:** 2026-11-08

## Overview

Heketon exposes a Model Context Protocol (MCP) server at `/mcp` (Streamable HTTP and Server-Sent Events) and over `stdio` so AI assistants—specifically Tencent Cloud WorkBuddy AI, Antigravity (`agy`), Claude Code, and Codex—can execute HR and Office Ops workflows. Today, `verify_caller_rbac` in `backend/app/mcp/McpAuthGuard.py` hardcodes every caller to `hr.lead@company.com` with role `HR`. Because of this hardcoded identity, the MCP server cannot distinguish between `HR`, `ADMIN`, and `INTERVIEWER` users, cannot enforce role-based access rules (such as hiding candidate salary data or blocking interviewers from approving action plans) based on a real logged-in session, and cannot attribute MCP tool actions to the actual human operator in the audit log.

This feature replaces the hardcoded MCP identity with a browser-based login and consent flow modeled after Canva's MCP connector screen. When an MCP session is unauthenticated, expires after its 24-hour lifetime, or when the user asks to switch accounts, the backend generates a signed one-time authorization link pointing to a dedicated Next.js page (`/mcp-authorize`). The user signs in as `HR`, `ADMIN`, or `INTERVIEWER`, reviews a static list of permissions granted to their role, and clicks **Allow**. The backend then binds that user identity and role to the MCP session for 24 hours across both HTTP/SSE and `stdio` transports, while also supporting standard OAuth 2.1 browser redirects for clients that open a browser automatically on connection.

## Analysis

### Contradictions Identified and Resolved (Inventive Catalyst)

1. **Transport Mismatch Across MCP Clients (Protocol OAuth 2.1 vs. In-Chat Authorization Link)**
   * **Contradiction:** Standard OAuth 2.1 MCP clients expect an HTTP `401 Unauthorized` response at connection time along with `/.well-known/oauth-authorization-server` metadata so the client application can open the system browser automatically. However, `stdio` subprocesses and SSE clients that do not implement full OAuth 2.1 Dynamic Client Registration fail outright if `/mcp` rejects the initial connection with HTTP `401`, and they cannot intercept mid-conversation HTTP `401` errors when a 24-hour token expires.
   * **Resolution:** Unify both entry paths behind the same Next.js `/mcp-authorize` consent page.
     * **Path A (In-Band Tool Challenge):** Every tool in `backend/app/mcp/McpTools.py` calls `verify_caller_rbac(ctx)`. When no valid 24-hour session exists, `verify_caller_rbac` raises `McpAuthRequiredException`, and a tool-registration wrapper catches it and returns a structured JSON response containing `authenticated: false`, `error_code: "401_MCP_AUTH_REQUIRED"`, and a clickable `authorization_url` (`http://localhost:3000/mcp-authorize?challenge=<signed_jwt>`). The AI agent presents this link directly in chat.
     * **Path B (OAuth 2.1 Redirect):** Expose `/.well-known/oauth-authorization-server`, `/api/v1/auth/mcp/oauth/authorize`, and `/api/v1/auth/mcp/oauth/token` (with PKCE `S256`). When an OAuth-capable client initiates `/authorize`, the backend wraps the OAuth parameters (`client_id`, `redirect_uri`, `state`, `code_challenge`) into the same signed `challenge` token and redirects the browser to `/mcp-authorize?challenge=<signed_jwt>`.

2. **Cross-Process State Isolation (`stdio` Subprocess vs. FastAPI Web Server)**
   * **Contradiction:** When a developer or evaluator connects via `stdio` (`uv run python -m app.mcp.McpServer`), the MCP server runs in its own OS process separate from the FastAPI server (`:8000`) that receives the browser's `POST /api/v1/auth/mcp/authorize` request from Next.js (`:3000`). Storing the authenticated MCP session only in a Python dictionary inside `McpAuthGuard.py` means the `stdio` process (or a second Uvicorn worker) will never see the browser login.
   * **Resolution:** Persist the active 24-hour MCP session state in PostgreSQL using the existing `vuser_token` column (`String(500)`) on `tblm_user` (`backend/app/model/UserModel.py`). When a user clicks **Allow** on `/mcp-authorize`, the backend writes a signed 24-hour session token (`MCP_ACTIVE:<issued_at>:<expires_at>:<jti>`) into that user's `vuser_token` column, clears any active MCP marker on other user rows, and writes an immutable `AuditLog` record (`MCP_SESSION_AUTHORIZED`). Both the FastAPI `/mcp` SSE handler and any standalone `stdio` MCP process query `tblm_user` (with a short in-memory cache) inside `verify_caller_rbac(ctx)` to resolve the active `User` and role without needing a database schema migration.

### Codebase Ground-Truth and Structural Findings

1. **Tool Return-Value Handling in `McpTools.py`**
   * Although all 17 tools in `backend/app/mcp/McpTools.py` call `await verify_caller_rbac(ctx)` on their first line, 11 of those tools discard the returned `McpCallerContext` object, and `record_interview_decision` currently queries `select(User).where(User.vrole == "HR")` directly instead of using the caller's identity.
   * By raising `McpAuthRequiredException` inside `verify_caller_rbac(ctx)` and intercepting it in a decorator applied during `register_heketon_mcp_tools`, all 17 tools will halt execution before touching the database whenever the session is unauthenticated or past its 24-hour expiration, returning the authorization URL to the agent. Additionally, `record_interview_decision` must be updated to check `caller.role` (blocking `INTERVIEWER`) and resolve the `User` row matching `caller.actor_id`.

2. **Account Switching and Session Inspection During Demos**
   * Once an MCP session is authorized for 24 hours, a user testing role boundaries (for example, switching from `HR` to `INTERVIEWER` to verify salary redaction and action plan restrictions) needs a way to change accounts without restarting the server or editing database rows manually.
   * Adding two MCP tools—`get_mcp_session_status` (returns current user email, role, remaining 24-hour TTL, and granted permissions) and `switch_or_logout_mcp_session` (revokes the active session in `tblm_user.vuser_token` and returns a fresh `/mcp-authorize?challenge=...&mode=switch` link)—lets the user switch roles at any point in the chat conversation.
   * Checking `backend/tests/unit/test_mcp_tools.py` confirms that `test_mcp_primitives_discovery` verifies tool presence using subset membership (`for exp in expected_tools: assert exp in tool_names`), so adding these session tools does not break existing discovery assertions.

3. **Frontend Route Guard Placement (`(full-width-pages)`)**
   * In the Next.js frontend, routes inside `src/app/[locale]/(admin)/` render the dashboard sidebar and enforce `isRouteAllowedForRole`, which redirects `INTERVIEWER` users away from HR pages.
   * Placing the consent screen at `frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx` isolates it from the admin shell and allows `HR`, `ADMIN`, and `INTERVIEWER` accounts to sign in, switch accounts, and review their static role permissions on a standalone centered card modeled after Canva's connector UI.

4. **Automated Test Suite Compatibility**
   * Existing unit and integration tests (`backend/tests/unit/test_mcp_tools.py`) call `verify_caller_rbac()` directly without an interactive browser login and assert `caller.role == "HR"` and `caller.actor_id == "hr.lead@company.com"`.
   * Following the existing pattern in `backend/app/core/AppSecurity.py`, when no explicit MCP session or test override flag is active and `"pytest" in sys.modules or settings.ENVIRONMENT == "test"`, `verify_caller_rbac` will fall back to the default `HR` test identity. Dedicated MCP authentication tests will toggle an explicit enforcement flag to test unauthenticated challenges, 24-hour expiration, role switching (`HR`, `ADMIN`, `INTERVIEWER`), and replay rejection.

### Secondary Trade-Offs and Risks

* **Single Active Session for Headerless/Stdio Clients:** When MCP clients do not send an `Authorization: Bearer <token>` header (such as `stdio` or headerless SSE connections), resolving the active session from `tblm_user.vuser_token` binds the workspace's active headerless MCP session to whichever user most recently completed `/mcp-authorize`. Clients that do send `Authorization: Bearer <mcp_access_token>` (via OAuth 2.1) are resolved per-token independently.
* **Challenge Replay Risk:** If an authorization URL printed in chat is clicked twice, a replay attack could re-bind a logged-out session. To prevent this, each challenge JWT carries a 10-minute expiration (`exp`) and a unique `jti` nonce that is marked consumed as soon as the user clicks **Allow** or **Deny**.

## Goals vs. Non-Goals

* **In-Scope Goals:**
  * Replace the static hardcoded identity in `verify_caller_rbac` (`backend/app/mcp/McpAuthGuard.py`) with dynamic resolution of `HR`, `ADMIN`, and `INTERVIEWER` users from `tblm_user`.
  * Enforce a 24-hour (`86400`-second) session lifetime stored in `tblm_user.vuser_token` (shared across FastAPI SSE and `stdio` processes) and backed by signed JWTs.
  * Return a structured authorization challenge containing a clickable Next.js `/mcp-authorize?challenge=...` URL whenever an MCP tool is called without an active or non-expired session.
  * Provide MCP tools (`get_mcp_session_status` and `switch_or_logout_mcp_session`) so users can check their active role or get a link to switch accounts (`HR` / `ADMIN` / `INTERVIEWER`) directly from chat.
  * Build the Canva-style `/mcp-authorize` page in Next.js (`frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx`) with inline account login/switching, static role-based permission checklists, and post-consent handling (both OAuth `redirect_uri` callback redirect and standalone "Return to your AI app" confirmation).
  * Expose OAuth 2.1 discovery and token exchange endpoints (`/.well-known/oauth-authorization-server`, `/api/v1/auth/mcp/oauth/authorize`, `/api/v1/auth/mcp/oauth/token`) for MCP clients that open a browser automatically.
  * Record `MCP_SESSION_AUTHORIZED` and `MCP_SESSION_REVOKED` events in the SHA-256 hash-chained audit log (`AuditLogService`).
  * Preserve non-interactive fallback in `pytest` so existing test suites continue to pass without manual browser steps.

* **Out-of-Scope Non-Goals:**
  * Candidate-facing MCP authentication (candidates interact only through WhatsApp/Email channels, never via MCP).
  * Granular per-scope checkboxes on the consent screen (permissions are strictly static and determined by the user's `HR`, `ADMIN`, or `INTERVIEWER` role).
  * Third-party social login providers (Google/GitHub OAuth); authentication validates against Heketon's internal `tblm_user` credentials and demo role switcher.
  * New PostgreSQL tables or destructive Alembic schema migrations (reuses `tblm_user.vuser_token` and `tblt_audit_log`).

## Alternatives Weighed

* **Pure Protocol-Level OAuth 2.1 (`HTTP 401` on `/mcp` Connect Only):** Rejected by author and architecture review because `stdio` connections (`uv run python -m app.mcp.McpServer`) and SSE clients that do not implement OAuth 2.1 Dynamic Client Registration cannot handle transport-level `401` responses or mid-session token expiration cleanly.
* **User-Selectable Scope Checkboxes on the Consent Screen:** Rejected by author in favor of static role-based permission lists (`HR`, `ADMIN`, `INTERVIEWER`) to keep RBAC deterministic and aligned with Heketon's 3-role accountability matrix.
* **Backend-Rendered Jinja/HTML Consent Page:** Rejected by author in favor of hosting `/mcp-authorize` inside the Next.js frontend (`frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx`) so the login and consent UI shares the application's frontend stack.
* **In-Memory-Only Session Dictionary in `McpAuthGuard.py`:** Rejected during technical review because `stdio` MCP subprocesses and FastAPI HTTP workers run in separate OS processes and cannot share an in-memory Python dictionary when the browser submits consent to FastAPI (`:8000`).

## Key Decisions & Staging for Next Steps

1. **Dual-Trigger Auth Flow (In-Band Tool Link + OAuth 2.1 Endpoints):** Support both clickable authorization links returned by MCP tools when a session is missing/expired and OAuth 2.1 `/authorize` + `/token` endpoints for clients that auto-launch the browser.
2. **Static Role-Scoped Permission Manifests:** Display deterministic capability and restriction checklists on `/mcp-authorize` based on whether the user is signed in as `HR`, `ADMIN`, or `INTERVIEWER`.
3. **24-Hour Cross-Process Session Persistence via `tblm_user.vuser_token`:** Store the active 24-hour MCP session state in `tblm_user.vuser_token` so both `/mcp` (SSE) and `stdio` transports resolve the same authenticated `User` immediately after browser consent.
4. **In-Chat Account Switching & Expiration Re-Auth:** Include `get_mcp_session_status` and `switch_or_logout_mcp_session` MCP tools plus inline account switching on `/mcp-authorize` so operators can switch between `HR`, `ADMIN`, and `INTERVIEWER` at any time or re-authenticate when the 24-hour TTL expires.
5. **Pytest Fallback Guard:** Keep automatic fallback to `hr.lead@company.com` (`HR`) when `"pytest" in sys.modules or settings.ENVIRONMENT == "test"` unless strict MCP auth test mode is explicitly enabled.
