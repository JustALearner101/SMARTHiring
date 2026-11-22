# Browser-Based MCP Authentication and Role-Scoped Consent Flow

*   **Author:** Akhtar Jaffan Ramadhan
*   **Status:** Draft
*   **Date:** 2026-11-08

--------------------------------------------------------------------------------

## Overview

Heketon provides a Model Context Protocol (MCP) server mounted at `/mcp` and `/api/mcp` over Streamable HTTP and Server-Sent Events (SSE), as well as a command-line `stdio` entrypoint (`uv run python -m app.mcp.McpServer`). External AI agents—including Tencent Cloud WorkBuddy AI, Antigravity (`agy`), Claude Code, and Codex—use this MCP server to query candidate applications, inspect interviewer calendars, draft and approve interview scheduling action plans, analyze interview transcripts, and verify the SHA-256 audit log chain.

Today, every MCP tool call is executed under a hardcoded identity (`hr.lead@company.com`, role `HR`) returned by `verify_caller_rbac` in `./backend/app/mcp/McpAuthGuard.py`. Because caller identity is static, the MCP server cannot verify who is operating the AI client, cannot enforce role boundaries between `HR`, `ADMIN`, and `INTERVIEWER` users based on an authenticated login session, and cannot record the actual human operator's email and role in `./backend/app/service/AuditLogService.py`.

This design introduces a browser-based login and role-scoped consent flow modeled after Canva's MCP authorization screen. When an MCP client invokes a tool without an active session, when a session passes its 24-hour time-to-live (TTL), or when the operator asks to switch accounts, the backend halts the tool call and issues a signed one-time authorization URL pointing to a standalone Next.js page (`/mcp-authorize`). On that page, the operator signs in (or switches between `HR`, `ADMIN`, and `INTERVIEWER` accounts), reviews a static list of permissions and restrictions for their role, and clicks **Allow**. The backend then binds the verified `User` record to the MCP session for 24 hours across both HTTP/SSE and `stdio` transports, while also exposing OAuth 2.1 authorization and token endpoints for MCP clients that open a browser window automatically upon connection.

## The Problem

1.  **Unverified Caller Identity and Missing Role Enforcement in MCP:**
    `verify_caller_rbac` in `./backend/app/mcp/McpAuthGuard.py` ignores caller credentials and returns a static `McpCallerContext` with `actor_id="hr.lead@company.com"` and `role="HR"`. Although `./backend/app/mcp/McpTools.py` contains role checks (such as redacting candidate salary data when `caller.role == "INTERVIEWER"` and blocking `INTERVIEWER` from drafting or approving action plans), those checks never trigger in normal MCP usage because no mechanism exists for an `INTERVIEWER` or `ADMIN` to authenticate their MCP session. In addition, `record_interview_decision` in `./backend/app/mcp/McpTools.py` queries the first `HR` user directly from PostgreSQL (`select(User).where(User.vrole == "HR")`) rather than attributing the hiring decision to the authenticated MCP operator.

2.  **Inconsistent Authorization Capabilities Across MCP Transports and Clients:**
    Target MCP hosts handle authentication differently. Spec-compliant OAuth 2.1 HTTP clients expect `/.well-known/oauth-authorization-server`, `/authorize`, and `/token` endpoints to launch a browser automatically when `/mcp` requires authorization. Conversely, `stdio` subprocesses (`uv run python -m app.mcp.McpServer`) and SSE clients that do not implement OAuth 2.1 Dynamic Client Registration cannot process transport-level HTTP `401` challenges or recover when a token expires mid-conversation. Relying only on transport-level HTTP `401` breaks `stdio` and non-OAuth SSE clients; relying only on environment variables prevents interactive login, consent display, and mid-session account switching.

3.  **Cross-Process State Separation Between FastAPI and `stdio` MCP Processes:**
    When a user completes login and consent in the browser (`http://localhost:3000/mcp-authorize`), the Next.js frontend submits the consent decision to the FastAPI HTTP server (`:8000`). However, an MCP server running via `stdio` executes in a separate operating system process with its own Python memory space. Storing authenticated MCP session state only in an in-memory Python dictionary inside `./backend/app/mcp/McpAuthGuard.py` leaves `stdio` processes and multi-worker HTTP deployments unaware that the user has logged in.

4.  **Preserving Non-Interactive Execution for Automated Test Suites:**
    The existing backend test suite (`./backend/tests/unit/test_mcp_tools.py`) executes 36+ unit and integration tests in headless environments without a browser or running Next.js server. Enforcing mandatory interactive browser authentication without a test-environment fallback would cause all existing MCP tool tests to fail.

## Goals

*   **Dynamic User and Role Resolution:** Replace the hardcoded `hr.lead@company.com` return value in `verify_caller_rbac` (`./backend/app/mcp/McpAuthGuard.py`) with live resolution against `tblm_user` (`./backend/app/model/UserModel.py`) supporting `HR`, `ADMIN`, and `INTERVIEWER` roles.
*   **24-Hour Session Lifetime Across HTTP/SSE and `stdio`:** Persist authorized MCP sessions for 24 hours (`86400` seconds) in PostgreSQL using the existing `tblm_user.vuser_token` column so both FastAPI `/mcp` (SSE) and standalone `stdio` subprocesses resolve the same authenticated `User` without requiring an Alembic schema migration.
*   **In-Band Authorization Challenge Links for All 17 Existing MCP Tools:** Ensure every tool in `./backend/app/mcp/McpTools.py` halts before executing business logic when no valid 24-hour session exists and returns a structured JSON response (`error_code: "401_MCP_AUTH_REQUIRED"`) containing a clickable, cryptographically signed 10-minute `/mcp-authorize?challenge=<jwt>` URL.
*   **OAuth 2.1 Discovery and Token Endpoints:** Expose `/.well-known/oauth-authorization-server`, `/api/v1/auth/mcp/oauth/authorize`, and `/api/v1/auth/mcp/oauth/token` (supporting PKCE `S256`) that route through the same `/mcp-authorize` consent page and issue 24-hour Bearer tokens.
*   **Canva-Modeled Next.js Consent Screen (`/mcp-authorize`):** Build `./frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx` displaying the connecting MCP server, the signed-in user's name/email/role badge, an inline account switcher (supporting both credential login and demo user selection), a static list of role-specific permissions and restrictions, and **Allow** / **Deny** controls.
*   **In-Chat Session Inspection and Account Switching:** Register two MCP session tools—`get_mcp_session_status` and `switch_or_logout_mcp_session`—allowing users to inspect their current role and remaining session time or generate a fresh browser link to switch between `HR`, `ADMIN`, and `INTERVIEWER` mid-conversation.
*   **Audit Trail Attribution:** Record `MCP_SESSION_AUTHORIZED` and `MCP_SESSION_REVOKED` events in `./backend/app/service/AuditLogService.py` and attribute all MCP tool executions (including `record_interview_decision`) to the authenticated user's email and role.
*   **Zero-Config `pytest` Compatibility:** Retain automatic fallback to `hr.lead@company.com` (`HR`) when `"pytest" in sys.modules` or `settings.ENVIRONMENT == "test"` unless an explicit test enforcement flag is enabled for MCP authentication tests.

## Non-Goals

*   **Candidate Authentication via MCP:** Job candidates interact only through WhatsApp and Email channels; candidates do not have accounts in `tblm_user` and cannot authenticate to `/mcp`.
*   **Customizable or User-Toggleable OAuth Scopes:** The consent page displays a static, non-editable permission checklist determined strictly by whether the authenticated user has role `HR`, `ADMIN`, or `INTERVIEWER`. Users cannot check or uncheck individual tool permissions.
*   **External Identity Providers (SSO/Social Login):** Login on `/mcp-authorize` authenticates exclusively against Heketon's internal `tblm_user` table via `/api/v1/auth/login` and `/api/v1/auth/users`.
*   **New Database Tables or Alembic Migrations:** Session persistence reuses `tblm_user.vuser_token` (`String(500)`) and audit events reuse `tblt_audit_log`.

## Open Questions

*   None at this stage; transport handling, session storage, 24-hour TTL, static role permissions, and Next.js page placement were resolved during the brainstorm phase.

## Critical User Journeys (CUJs)

### CUJ 1: First-Time or Expired MCP Tool Invocation via In-Chat Authorization Link

*   **Given:** The operator connects Tencent WorkBuddy AI, Antigravity (`agy`), Claude Code, or Codex to Heketon's MCP server (via `/mcp` SSE or `stdio`), and either no MCP session has been authorized yet or the previous session's 24-hour TTL has elapsed.
*   **When:** The operator asks the AI agent to perform an action (for example, *"Cari profil kandidat Rina"*), causing the agent to invoke `get_candidate_profile` in `./backend/app/mcp/McpTools.py`.
*   **Then:**
    1.  `verify_caller_rbac` detects that no non-expired session exists and raises `McpAuthRequiredException` with a signed 10-minute challenge URL (`http://localhost:3000/mcp-authorize?challenge=<jwt>`).
    2.  The MCP tool wrapper returns `{ "authenticated": false, "error_code": "401_MCP_AUTH_REQUIRED", "authorization_url": "http://localhost:3000/mcp-authorize?challenge=<jwt>", ... }` to the agent.
    3.  The agent displays the clickable `authorization_url` in chat and prompts the operator to sign in and approve access.
    4.  The operator clicks the link, signs in as `hr.admin` (`hr.lead@company.com`, role `HR`) on `/mcp-authorize`, reviews the static `HR` permission list, and clicks **Allow**.
    5.  The backend records `MCP_ACTIVE:<iat>:<exp>:<jti>` in `tblm_user.vuser_token` with a 24-hour expiry, writes an `MCP_SESSION_AUTHORIZED` audit log, and the browser shows a confirmation card instructing the operator to return to their AI chat.
    6.  When the operator tells the agent they have approved access, the agent retries `get_candidate_profile`, which now succeeds under `hr.lead@company.com` (`HR`).

### CUJ 2: Switching Role from `HR` to `INTERVIEWER` Mid-Session to Enforce RBAC Restrictions

*   **Given:** An MCP session is currently active under `hr.lead@company.com` (`role="HR"`), and the operator wants to switch to an interviewer account (`budi.santoso@company.com`, `role="INTERVIEWER"`).
*   **When:** The operator asks the agent *"Ganti akun MCP ke interviewer"* (or *"Logout MCP"*), invoking `switch_or_logout_mcp_session`.
*   **Then:**
    1.  `switch_or_logout_mcp_session` clears the active `vuser_token` marker in PostgreSQL, writes an `MCP_SESSION_REVOKED` audit log entry, and returns a fresh `/mcp-authorize?challenge=<jwt>&mode=switch` URL.
    2.  The operator opens the link in the browser, selects **Switch Account** on the consent card, chooses or logs in as `Budi Santoso` (`INTERVIEWER`), sees the updated static permission list (showing that confidential salary data and action plan approvals are restricted for `INTERVIEWER`), and clicks **Allow**.
    3.  On subsequent MCP calls in chat:
        *   Calling `get_candidate_profile` returns the candidate's profile with salary fields masked as `[CONFIDENTIAL_SALARY_LOCKED]`.
        *   Calling `draft_action_plan`, `approve_action_plan`, or `record_interview_decision` is rejected with `403_MCP_PERMISSION_DENIED`.

### CUJ 3: Protocol-Level OAuth 2.1 Browser Redirect for Spec-Compliant MCP Clients

*   **Given:** An OAuth 2.1-capable MCP client initiates authorization against `GET /api/v1/auth/mcp/oauth/authorize` with `client_id`, `redirect_uri`, `response_type=code`, `state`, and `code_challenge` (`S256`).
*   **When:** The client opens the system browser to `/api/v1/auth/mcp/oauth/authorize`.
*   **Then:**
    1.  The backend packages the OAuth query parameters into a signed 10-minute challenge token and redirects (`HTTP 302`) the browser to `http://localhost:3000/mcp-authorize?challenge=<jwt>`.
    2.  The operator logs in and clicks **Allow** on the Next.js consent card.
    3.  The backend generates a one-time authorization `code` bound to the PKCE `code_challenge` and the authenticated `User`, and Next.js redirects the browser to `<redirect_uri>?code=<code>&state=<state>`.
    4.  The MCP client exchanges `code` and `code_verifier` at `POST /api/v1/auth/mcp/oauth/token`, receives a 24-hour `access_token` JWT, and sends `Authorization: Bearer <access_token>` on subsequent `/mcp` requests.

## Technical Plan (Architecture)

### 1. System Topology and End-to-End Flow

The architecture converges two client entry paths—in-band MCP tool challenges (used by `stdio` and headerless SSE clients) and OAuth 2.1 redirects (used by clients that auto-open a browser)—onto a single Next.js authorization page (`/mcp-authorize`) and a shared PostgreSQL session state in `tblm_user.vuser_token`.

```text
+-------------------------------------------------------------------------+
| MCP Clients (WorkBuddy AI / Antigravity agy / Claude Code / Codex)      |
+--------------------+-----------------------------------+----------------+
                     |                                   |
   Path A: Tool Call | (/mcp SSE or stdio)               | Path B: OAuth 2.1
   (No Session/Exp)  v                                   v (GET /oauth/authorize)
+--------------------+-------------------+   +-----------+----------------+
| McpTools Wrapper + verify_caller_rbac  |   | AuthController             |
| (backend/app/mcp/McpAuthGuard.py)      |   | (/api/v1/auth/mcp/oauth/*) |
+--------------------+-------------------+   +-----------+----------------+
                     |                                   |
                     | Issues signed 10m challenge JWT   | 302 Redirect with
                     | in JSON tool response             | challenge JWT
                     +-----------------+-----------------+
                                       |
                                       v
             +---------------------------------------------------+
             | Next.js Consent UI (/mcp-authorize?challenge=...) |
             | - Displays active user, role badge & switcher     |
             | - Renders static HR / ADMIN / INTERVIEWER rules   |
             +-------------------------+-------------------------+
                                       |
                                       | POST /api/v1/auth/mcp/authorize
                                       | (Bearer <user_jwt> + challenge)
                                       v
             +---------------------------------------------------+
             | AuthService.authorize_mcp_session                 |
             | - Verifies challenge JWT + consumes jti nonce     |
             | - Writes MCP_ACTIVE:<iat>:<exp>:<jti> (24h TTL)   |
             |   to tblm_user.vuser_token in PostgreSQL          |
             | - Logs MCP_SESSION_AUTHORIZED in tblt_audit_log   |
             +---------------------------------------------------+
```

```mermaid
sequenceDiagram
    autonumber
    participant Client as MCP Client (SSE / stdio)
    participant Tool as McpTools + verify_caller_rbac
    participant DB as PostgreSQL (tblm_user)
    participant Browser as Next.js (/mcp-authorize)
    participant AuthAPI as FastAPI (/api/v1/auth/mcp/*)

    Client->>Tool: Invoke MCP tool (e.g. get_candidate_profile)
    Tool->>DB: Check Bearer JWT or active MCP_ACTIVE marker in tblm_user.vuser_token
    alt Session Missing or Expired (> 86400s)
        Tool-->>Client: Return {authenticated: false, error_code: "401_MCP_AUTH_REQUIRED", authorization_url}
        Client->>Browser: Operator opens authorization_url
        Browser->>AuthAPI: GET /api/v1/auth/mcp/challenge?challenge=<jwt>
        AuthAPI-->>Browser: Challenge metadata + ROLE_PERMISSIONS_MANIFEST
        opt Operator not signed in or switches account
            Browser->>AuthAPI: POST /api/v1/auth/login (or select demo account)
            AuthAPI-->>Browser: User JWT + UserDTO (HR / ADMIN / INTERVIEWER)
        end
        Browser->>AuthAPI: POST /api/v1/auth/mcp/authorize {challenge, decision: "ALLOW"}
        AuthAPI->>DB: Clear old MCP_ACTIVE markers, set user.vuser_token = "MCP_ACTIVE:<iat>:<exp>:<jti>"
        AuthAPI->>DB: Insert AuditLog (MCP_SESSION_AUTHORIZED)
        AuthAPI-->>Browser: {status: "AUTHORIZED", expires_at, mcp_access_token, redirect_url}
    end
    Client->>Tool: Retry MCP tool invocation
    Tool->>DB: Read active user where vuser_token like 'MCP_ACTIVE:%' and exp > now
    DB-->>Tool: User (vemail, vrole, nid)
    Tool-->>Client: Role-scoped tool output
```

### 2. Cross-Process Session Storage and Token Specification

To share session state between the FastAPI web server (`:8000`) and standalone `stdio` subprocesses (`uv run python -m app.mcp.McpServer`) without adding database tables, the backend uses `tblm_user.vuser_token` (`String(500)`) alongside signed JWTs:

1.  **Challenge Token (`typ: "mcp_challenge"`, TTL = 600 seconds / 10 minutes):**
    *   Signed with `settings.SECRET_KEY` (`HS256`).
    *   Claims: `{"typ": "mcp_challenge", "jti": "<uuid4>", "mode": "login" | "switch" | "oauth", "client_id": "...", "redirect_uri": "...", "state": "...", "code_challenge": "...", "code_challenge_method": "S256", "iat": <epoch>, "exp": <epoch + 600>}`.
    *   Consumed `jti` values are tracked in an in-memory set (`_CONSUMED_CHALLENGE_JTIS`) and bound to the resulting session `jti` in `tblm_user.vuser_token` so a challenge link cannot be replayed after **Allow** or **Deny**.
2.  **Active Session Marker in `tblm_user.vuser_token` (TTL = 86400 seconds / 24 hours):**
    *   Format: `MCP_ACTIVE:<issued_at_epoch>:<expires_at_epoch>:<session_jti>` (fewer than 90 characters, fitting well within `String(500)`).
    *   When `AuthService.authorize_mcp_session` approves a challenge for `user_id`:
        1.  It executes an `UPDATE tblm_user SET vuser_token = NULL WHERE vuser_token LIKE 'MCP_ACTIVE:%'` to ensure only the newly authorized user holds the active workspace session for headerless/`stdio` callers.
        2.  It sets `user.vuser_token = f"MCP_ACTIVE:{iat}:{exp}:{session_jti}"` where `exp = iat + 86400` and commits the transaction.
3.  **Bearer Access Token (`typ: "mcp_access"`, TTL = 86400 seconds / 24 hours):**
    *   Issued to OAuth 2.1 clients via `POST /api/v1/auth/mcp/oauth/token` and returned in `POST /api/v1/auth/mcp/authorize`.
    *   Claims: `{"typ": "mcp_access", "sub": str(user.nid), "email": user.vemail, "username": user.vusername, "name": user.vname, "role": user.vrole, "jti": session_jti, "iat": iat, "exp": exp}`.

### 3. Caller Resolution Order in `verify_caller_rbac`

`verify_caller_rbac(ctx: Context | None = None)` in `./backend/app/mcp/McpAuthGuard.py` resolves caller identity in the following strict order:

1.  **HTTP `Authorization: Bearer <token>` Header (if present on `ctx.request_context`):**
    *   Extracts the Bearer token from the incoming HTTP/SSE request headers if available.
    *   Decodes the JWT using `decode_access_token`. If valid, non-expired, and `role in {"HR", "ADMIN", "INTERVIEWER"}`, queries `tblm_user` by `nid` to verify `vstatus == "ACTIVE"` and returns `McpCallerContext(actor_id=user.vemail, role=user.vrole, client_name="MCPBearerClient", user_id=user.nid, username=user.vusername, session_expires_at=exp)`.
2.  **Active Bound Session in PostgreSQL (`tblm_user.vuser_token`):**
    *   Queries `select(User).where(User.vuser_token.like("MCP_ACTIVE:%"), User.vstatus == "ACTIVE")`.
    *   Parses `MCP_ACTIVE:<iat>:<exp>:<jti>`.
    *   If `now_epoch < exp`, returns `McpCallerContext` populated with `actor_id=user.vemail`, `role=user.vrole`, `user_id=user.nid`, `username=user.vusername`, and `session_expires_at=exp`.
    *   If `now_epoch >= exp` (24-hour TTL expired), clears `user.vuser_token = None` in PostgreSQL and proceeds to step 3.
3.  **Automated Test Fallback (`pytest` / `ENVIRONMENT == "test"`):**
    *   If `("pytest" in sys.modules or settings.ENVIRONMENT == "test")` and `_ENFORCE_MCP_AUTH_IN_TESTS` is `False`, returns the default test context `McpCallerContext(actor_id=env_actor, role="HR", client_name="OfficeOpsHR")` so existing unit and integration tests continue to run without browser interaction.
4.  **Unauthenticated / Expired Challenge Issuance:**
    *   Generates a signed 10-minute challenge token via `create_mcp_challenge_token(mode="login")` and constructs `authorization_url = f"{frontend_base_url}/mcp-authorize?challenge={challenge_token}"`.
    *   Raises `McpAuthRequiredException(authorization_url=authorization_url, expires_in_seconds=600, message=...)`.

### 4. MCP Tool Interception and Session Management Tools

In `./backend/app/mcp/McpTools.py`:

1.  **Uniform Exception Interception Wrapper:**
    *   Wrap `@mcp.tool` registration inside `register_heketon_mcp_tools` so that if any tool raises `McpAuthRequiredException`, the wrapper catches it and returns a structured dictionary instead of an unhandled server traceback:
        ```json
        {
          "success": false,
          "authenticated": false,
          "status": "MCP_AUTH_REQUIRED",
          "error_code": "401_MCP_AUTH_REQUIRED",
          "authorization_url": "http://localhost:3000/mcp-authorize?challenge=...",
          "expires_in_seconds": 600,
          "message": "Sesi MCP belum terautentikasi atau telah kedaluwarsa (batas waktu 24 jam). Silakan login dan berikan persetujuan akses melalui tautan otorisasi berikut.",
          "instruction_for_agent": "WAJIB: Tampilkan authorization_url sebagai tautan yang dapat diklik kepada pengguna agar mereka dapat login dan menekan Allow di browser (/mcp-authorize). Setelah pengguna mengonfirmasi sudah login, panggil kembali tool ini."
        }
        ```
2.  **New MCP Session Tools:**
    *   `get_mcp_session_status`: Inspects the current session without throwing an error if unauthenticated. Returns `authenticated` (`bool`), `user` (`email`, `name`, `username`, `role`), `expires_at`, `remaining_seconds`, `permissions` (from `ROLE_PERMISSIONS_MANIFEST`), and a `switch_account_url` so the operator can check who they are logged in as at any time.
    *   `switch_or_logout_mcp_session`: Clears any `MCP_ACTIVE:%` token in `tblm_user.vuser_token`, records `MCP_SESSION_REVOKED` in `AuditLogService`, and returns a fresh `authorization_url` (`http://localhost:3000/mcp-authorize?challenge=...&mode=switch`) so the operator can switch between `HR`, `ADMIN`, and `INTERVIEWER` or log out.
3.  **Role Enforcement Fix in `record_interview_decision`:**
    *   Update `record_interview_decision` in `./backend/app/mcp/McpTools.py` to capture `caller = await verify_caller_rbac(ctx)`, reject `caller.role == "INTERVIEWER"` with `403_MCP_PERMISSION_DENIED`, and resolve the acting `User` record using `User.vemail == caller.actor_id` (falling back to `User.vrole == "HR"` only if the test actor email is not in `tblm_user`).

### 5. Static Role-Scoped Permission Manifest

Both the backend (`./backend/app/mcp/McpAuthGuard.py`) and the Next.js consent screen (`./frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx`) use a deterministic permission manifest per role:

| Role | Allowed Capabilities (`allowed: true`) | Restricted Capabilities (`allowed: false`) |
| :--- | :--- | :--- |
| **`HR`** | • Read candidate ATS profiles and confidential salary expectations<br>• Search employee contacts and inspect calendar availability across WIB/WITA/WIT<br>• Draft interview scheduling ActionPlans and run autonomous rescheduling triage (max 3 rounds)<br>• Approve, reject, and undo high-impact external WhatsApp/Email dispatches<br>• Analyze interview transcripts and record final hiring decisions (`ADVANCE` / `HOLD` / `REJECT`) | • None within HR operational scope |
| **`INTERVIEWER`** | • Search employee directory and inspect calendar slot conflicts<br>• Read assigned candidate profiles (non-salary fields)<br>• Run post-interview competency analysis (`C1–C4` / `H1–H4`) when recording consent is `GRANTED` | • **Blocked:** View confidential candidate salary data (`[CONFIDENTIAL_SALARY_LOCKED]`)<br>• **Blocked:** Draft, approve, reject, or undo scheduling ActionPlans (`403_MCP_PERMISSION_DENIED`)<br>• **Blocked:** Record final HR hiring decisions (`403_MCP_PERMISSION_DENIED`) |
| **`ADMIN`** | • Full access to verify the SHA-256 tamper-evident audit chain (`verify_audit_chain`)<br>• Read all candidate profiles, contacts, operational policies, holidays, and rubrics<br>• Full administrative governance over scheduling ActionPlans and interview sessions | • None (full administrative and audit access) |

### 6. FastAPI Endpoints (`AuthController.py` & `main.py`)

Mount the following endpoints under `/api/v1/auth` in `./backend/app/controller/AuthController.py` (plus root discovery in `./backend/app/main.py`):

1.  `GET /api/v1/auth/mcp/challenge`:
    *   Query param: `challenge: str | None = None`.
    *   Validates the signed challenge JWT (or creates a fresh 10-minute challenge if omitted), returns `McpChallengeInfoDTO` containing `valid`, `expires_in_seconds`, `mode`, `client_name`, `redirect_uri`, `active_session` (if a user is currently bound in `tblm_user.vuser_token`), and `role_permissions` (`ROLE_PERMISSIONS_MANIFEST`).
2.  `POST /api/v1/auth/mcp/authorize`:
    *   Requires `current_user: User = Depends(get_current_user)`.
    *   Request body (`McpAuthorizeRequestDTO`): `{ "challenge": "<jwt>", "decision": "ALLOW" | "DENY" }`.
    *   If `decision == "DENY"`, marks the challenge `jti` as consumed, logs `MCP_SESSION_DENIED`, and returns `{ "status": "DENIED", "redirect_url": "<redirect_uri>?error=access_denied&state=..." }`.
    *   If `decision == "ALLOW"`, verifies the challenge JWT, binds `current_user` for 24 hours (`86400` seconds) in `tblm_user.vuser_token`, writes `MCP_SESSION_AUTHORIZED` to `AuditLogService`, and if `redirect_uri` was present in the challenge, generates a one-time OAuth `code` and returns `redirect_url = f"{redirect_uri}?code={code}&state={state}"`.
3.  `POST /api/v1/auth/mcp/logout`:
    *   Clears any `MCP_ACTIVE:%` token in `tblm_user.vuser_token`, logs `MCP_SESSION_REVOKED`, and returns a fresh challenge URL.
4.  `GET /.well-known/oauth-authorization-server` (and `GET /.well-known/oauth-protected-resource`):
    *   Returns RFC 8414 metadata pointing `authorization_endpoint` to `/api/v1/auth/mcp/oauth/authorize`, `token_endpoint` to `/api/v1/auth/mcp/oauth/token`, `registration_endpoint` to `/api/v1/auth/mcp/oauth/register`, and `code_challenge_methods_supported: ["S256", "plain"]`.
5.  `GET /api/v1/auth/mcp/oauth/authorize`, `POST /api/v1/auth/mcp/oauth/token`, and `POST /api/v1/auth/mcp/oauth/register`:
    *   `GET /oauth/authorize` packs `client_id`, `redirect_uri`, `state`, `code_challenge`, and `code_challenge_method` into a challenge JWT and returns an `HTTP 302` redirect to `http://localhost:3000/mcp-authorize?challenge=<jwt>`.
    *   `POST /oauth/token` validates the one-time authorization `code` and PKCE `code_verifier` (`SHA-256(code_verifier) == code_challenge`) and returns `{ "access_token": "<24h_mcp_jwt>", "token_type": "Bearer", "expires_in": 86400, "scope": "mcp:role:<ROLE>" }`.
    *   `POST /oauth/register` accepts RFC 7591 Dynamic Client Registration payloads from MCP clients and returns a deterministic `client_id`.

### 7. Frontend Next.js Consent UI (`/mcp-authorize`)

Create `./frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx`:

*   **Layout Isolation:** Located under `(full-width-pages)` so it renders as a centered card without the dashboard sidebar/header and is accessible to all roles (`HR`, `ADMIN`, `INTERVIEWER`). Also register `/mcp-authorize` as allowed for all roles in `./frontend/src/utils/rbac.ts`.
*   **Card States:**
    1.  **Unauthenticated / Account Switch Drawer:** If `useAuth()` has no logged-in user or the operator clicks **"Switch account"**, renders both:
        *   **Quick Demo Role Pills** fetched from `authService.listDemoUsers()` (`/api/v1/auth/users`) for 1-click switching between `HR`, `INTERVIEWER`, and `ADMIN`.
        *   **Standard Username & Password Form** calling `useAuth().login({ username, password })`.
    2.  **Canva-Style Consent View:** When a user is active in `useAuth()`:
        *   Displays the connector header (*"Heketon MCP Connector would like access to your SmartHiring account"*).
        *   Displays the signed-in account pill (avatar initials, `user.name`, `user.email`, color-coded role badge `HR` / `ADMIN` / `INTERVIEWER`, and a `Switch accounts` button).
        *   Renders the static permission checklist for `user.role` (green checkmarks for granted capabilities and lock icons for role restrictions).
        *   Displays the 24-hour session lifetime and SHA-256 audit logging notice.
        *   Provides **"Allow Access (24h)"** and **"Cancel"** buttons.
    3.  **Post-Consent Screen:**
        *   If the backend response includes `redirect_url` (OAuth 2.1 flow), automatically redirects via `window.location.assign(redirect_url)`.
        *   Otherwise, transitions to an authorized state displaying the bound account, role, 24-hour expiration timestamp, a **"Switch Account / Revoke"** button, and instructions to return to the AI chat window.

## Alternatives Considered

### Alternative A: Pure Protocol-Level OAuth 2.1 (`HTTP 401` on `/mcp` Connect Only)

*   **Pros:** Follows the MCP HTTP Authorization specification strictly without requiring custom MCP session tools or in-band tool error payloads.
*   **Cons:** Rejects initial SSE connections with `HTTP 401` and relies entirely on the MCP host to implement RFC 8414 discovery, RFC 7591 Dynamic Client Registration, and automatic browser launching. It cannot work over `stdio` (`uv run python -m app.mcp.McpServer`), fails on SSE clients that do not implement OAuth 2.1 DCR, and drops the SSE transport stream abruptly if a token expires mid-conversation.
*   **Reason for Rejection:** Rejected by author: The solution must support Tencent WorkBuddy AI, Antigravity (`agy`), Claude Code, and Codex across both SSE and `stdio`, and must allow the AI agent to present a new login link in chat when a 24-hour session expires.

### Alternative B: User-Selectable Scope Checkboxes on the Consent Screen

*   **Pros:** Allows an `HR` or `ADMIN` user to restrict an AI session to read-only operations by unchecking write scopes on `/mcp-authorize`.
*   **Cons:** Introduces per-session custom scope matrices that diverge from Heketon's three-role RBAC model (`HR`, `ADMIN`, `INTERVIEWER`), complicates UI clarity on the consent screen, and creates ambiguous failure states when a user logs in as `HR` but unchecks a permission required mid-workflow.
*   **Reason for Rejection:** Rejected by author: Static role-scoped permission checklists (`HR`, `ADMIN`, `INTERVIEWER`) are preferred over customizable scope checkboxes.

### Alternative C: Backend-Rendered HTML Consent Page Served Directly by FastAPI

*   **Pros:** Eliminates the dependency on the Next.js frontend server (`:3000`) during interactive browser login because FastAPI (`:8000`) renders the HTML form directly.
*   **Cons:** Duplicates authentication state, styling, and demo role-switching logic outside `./frontend/src/context/AuthContext.tsx`, and breaks visual consistency with the rest of the Next.js application.
*   **Reason for Rejection:** Rejected by author: The login and consent UI should live in the Next.js frontend as a dedicated page (`/mcp-authorize`).

### Alternative D: In-Memory-Only Session Dictionary in `McpAuthGuard.py`

*   **Pros:** Zero database queries during `verify_caller_rbac(ctx)`.
*   **Cons:** When the MCP server runs via `stdio` (`uv run python -m app.mcp.McpServer`) or across multiple Uvicorn workers, the OS process executing MCP tools has a separate memory space from the FastAPI process receiving `POST /api/v1/auth/mcp/authorize` from the browser. The `stdio` process never sees the in-memory update.
*   **Reason for Rejection:** Rejected by author: Storing the active 24-hour session marker in `tblm_user.vuser_token` in PostgreSQL guarantees cross-process visibility without requiring a schema migration.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Challenge tokens are signed with `settings.SECRET_KEY` (`HS256`), expire after 10 minutes (`600` seconds), and include a unique `jti` nonce that is invalidated upon first use (`ALLOW` or `DENY`) to prevent replay attacks.
    *   OAuth 2.1 token exchange enforces PKCE (`S256` and `plain`) verification before issuing a 24-hour `mcp_access` JWT.
    *   `INTERVIEWER` sessions are strictly blocked from viewing candidate salary fields (`[CONFIDENTIAL_SALARY_LOCKED]`) and from calling `draft_action_plan`, `approve_action_plan`, `reject_action_plan`, `undo_action_plan`, or `record_interview_decision`.
    *   Every session authorization, denial, and revocation is recorded in the SHA-256 hash-chained `tblt_audit_log` table via `./backend/app/service/AuditLogService.py`.
*   **Performance & Latency:**
    *   `verify_caller_rbac` caches the active `tblm_user.vuser_token` lookup in memory for up to 2 seconds per process so burst tool calls within a single turn do not issue redundant PostgreSQL queries while still reflecting account switches within 2 seconds across `stdio` and SSE processes.
*   **Rollout & Backward Compatibility:**
    *   No Alembic migrations are required because `tblm_user.vuser_token` (`String(500)`) already exists in the schema.
    *   Automated test suites (`pytest` / `ENVIRONMENT == "test"`) retain automatic fallback to `hr.lead@company.com` (`HR`) unless `_ENFORCE_MCP_AUTH_IN_TESTS` is enabled.

--------------------------------------------------------------------------------

### Additional Resources

*   `./docs/ARCHITECTURE_AND_SPEC.md` — Five Pillars of Agent Accountability (`SOURCES`, `PERMISSIONS`, `APPROVAL`, `LIMITS`, `RECORD`).
*   `./docs/designs/mcp_browser_auth_consent.md` — Predecessor EGM brainstorm RFC brief.
*   `./backend/app/mcp/McpAuthGuard.py` and `./backend/app/mcp/McpTools.py` — Existing MCP RBAC guard and 17 tool implementations.

### Future Improvements

*   **Per-Client Concurrent Session Table:** If multiple human operators need to share a single remote headerless SSE server simultaneously under different accounts without using OAuth 2.1 Bearer tokens, a dedicated `tblt_mcp_session` table keyed by MCP transport `session_id` can be added in a future migration.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `./backend/app/mcp/McpSchemas.py` (Modify)

*   **Type / Scope:** Backend MCP Pydantic Schemas.
*   **Rationale:** `McpCallerContext` must carry optional user metadata (`user_id`, `username`, `name`, `session_expires_at`, `auth_source`) resolved from `tblm_user` or Bearer JWTs so MCP tools and session status endpoints can report the active operator's profile and remaining 24-hour TTL.
*   **Proposed Changes:**
    *   Extend `McpCallerContext` with optional fields `user_id: int | None = None`, `username: str | None = None`, `name: str | None = None`, `session_expires_at: int | None = None`, and `auth_source: str = "session"`.
    *   Add `McpPermissionItem(BaseModel)` with fields `code: str`, `label: str`, `description: str`, and `allowed: bool`.

#### 2. `./backend/app/mcp/McpAuthGuard.py` (Modify)

*   **Type / Scope:** Backend MCP Authentication, Challenge Issuance, and RBAC Resolution Module.
*   **Rationale:** Currently hardcodes `hr.lead@company.com` (`HR`) and lacks challenge generation, 24-hour session validation against `tblm_user.vuser_token`, Bearer token verification, and static role permission definitions.
*   **Proposed Changes:**
    *   Define constants `MCP_SESSION_TTL_SECONDS = 86400` (24 hours), `MCP_CHALLENGE_TTL_SECONDS = 600` (10 minutes), and `MCP_TOKEN_PREFIX = "MCP_ACTIVE:"`.
    *   Define `ROLE_PERMISSIONS_MANIFEST: dict[str, list[dict[str, Any]]]` mapping `HR`, `ADMIN`, and `INTERVIEWER` to their static allowed and restricted permission items.
    *   Define `McpAuthRequiredException(Exception)` holding `authorization_url`, `challenge_token`, `expires_in_seconds`, `reason`, and `to_tool_response() -> dict[str, Any]`.
    *   Implement `get_frontend_base_url() -> str` resolving the frontend origin from `FRONTEND_URL` environment variable or the first entry in `settings.BACKEND_CORS_ORIGINS` (`http://localhost:3000`).
    *   Implement `create_mcp_challenge_token(...) -> str` and `verify_mcp_challenge_token(token: str, consume: bool = False) -> dict[str, Any]` using `jwt.encode` / `jwt.decode` with `settings.SECRET_KEY` and tracking consumed `jti` nonces in `_CONSUMED_CHALLENGE_JTIS`.
    *   Implement helper functions `parse_mcp_session_marker(vuser_token: str | None) -> tuple[int, int, str] | None`, `format_mcp_session_marker(iat: int, exp: int, jti: str) -> str`, `get_active_mcp_session_from_db(db: AsyncSession) -> tuple[User, int, int, str] | None`, and `revoke_active_mcp_sessions_in_db(db: AsyncSession) -> list[str]`.
    *   Implement `set_enforce_mcp_auth_in_tests(enabled: bool) -> None` so unit tests can toggle strict MCP auth enforcement on and off deterministically.
    *   Update `verify_caller_rbac(ctx: Context | None = None) -> McpCallerContext` to:
        1.  Inspect `ctx` for an HTTP `Authorization: Bearer <token>` header and validate it against `tblm_user`.
        2.  Query `tblm_user` via `AsyncSessionLocal()` for a row with `vuser_token LIKE 'MCP_ACTIVE:%'` and `vstatus == 'ACTIVE'`, verifying `now_epoch < exp` (clearing expired markers if `now_epoch >= exp`).
        3.  Fall back to `McpCallerContext(actor_id=env_actor, role="HR", client_name="OfficeOpsHR")` when running under `pytest` or `settings.ENVIRONMENT == "test"` if `_ENFORCE_MCP_AUTH_IN_TESTS` is `False`.
        4.  Otherwise raise `McpAuthRequiredException` with a signed `/mcp-authorize?challenge=<jwt>` URL.

#### 3. `./backend/app/mcp/McpTools.py` (Modify)

*   **Type / Scope:** Backend MCP Tool Registration and RBAC Enforcement.
*   **Rationale:** All 17 existing tools must cleanly return the structured `401_MCP_AUTH_REQUIRED` challenge dictionary when `verify_caller_rbac` raises `McpAuthRequiredException`, `record_interview_decision` must enforce `caller.role` and attribute decisions to the authenticated user, and operators need MCP tools to inspect or switch their active session from chat.
*   **Proposed Changes:**
    *   Add a tool-wrapping decorator in `register_heketon_mcp_tools` (or wrap `mcp.tool`) that catches `McpAuthRequiredException` and returns `exc.to_tool_response()`.
    *   Register `get_mcp_session_status(ctx: Context | None = None) -> dict[str, Any]` to return the current session status (`authenticated`, `user`, `role`, `expires_at`, `remaining_seconds`, `permissions`, and `switch_account_url`).
    *   Register `switch_or_logout_mcp_session(reason: str = "switch_account", ctx: Context | None = None) -> dict[str, Any]` to clear `MCP_ACTIVE:%` markers in `tblm_user.vuser_token`, write `MCP_SESSION_REVOKED` to `AuditLogService`, and return a fresh `/mcp-authorize?challenge=<jwt>&mode=switch` link.
    *   Update `record_interview_decision` to capture `caller = await verify_caller_rbac(ctx)`, return `403_MCP_PERMISSION_DENIED` when `caller.role == "INTERVIEWER"`, and look up the acting `User` by `User.vemail == caller.actor_id` before falling back to `User.vrole == "HR"`.

#### 4. `./backend/app/dto/AuthDTO.py` (Modify)

*   **Type / Scope:** Backend Authentication Pydantic DTOs.
*   **Rationale:** New request and response schemas are required for the `/api/v1/auth/mcp/*` challenge inspection, consent authorization, logout, and OAuth 2.1 token endpoints.
*   **Proposed Changes:**
    *   Add `McpPermissionItemDTO(BaseDTO)` (`code`, `label`, `description`, `allowed`).
    *   Add `McpActiveSessionDTO(BaseDTO)` (`authenticated`, `user: UserDTO | None`, `issued_at: int | None`, `expires_at: int | None`, `remaining_seconds: int`).
    *   Add `McpChallengeInfoDTO(BaseDTO)` (`valid: bool`, `challenge: str`, `mode: str`, `client_name: str`, `redirect_uri: str | None`, `state: str | None`, `expires_in_seconds: int`, `session_ttl_seconds: int`, `active_session: McpActiveSessionDTO`, `role_permissions: dict[str, list[McpPermissionItemDTO]]`).
    *   Add `McpAuthorizeRequestDTO(BaseDTO)` (`challenge: str`, `decision: Literal["ALLOW", "DENY"] = "ALLOW"`).
    *   Add `McpAuthorizeResponseDTO(BaseDTO)` (`status: str`, `decision: str`, `user: UserDTO | None`, `role: str | None`, `mcp_access_token: str | None`, `expires_at: int | None`, `expires_in_seconds: int`, `permissions: list[McpPermissionItemDTO]`, `redirect_url: str | None`).
    *   Add `McpLogoutResponseDTO(BaseDTO)` (`revoked: bool`, `revoked_users: list[str]`, `authorization_url: str`).

#### 5. `./backend/app/service/AuthService.py` (Modify)

*   **Type / Scope:** Backend Authentication Business Logic Service.
*   **Rationale:** Centralizes challenge inspection, 24-hour session binding in `tblm_user.vuser_token`, OAuth 2.1 authorization code issuance/exchange with PKCE, and `AuditLogService` recording.
*   **Proposed Changes:**
    *   Add `inspect_mcp_challenge(challenge: str | None) -> McpChallengeInfoDTO` to validate or issue a challenge token, load any active `MCP_ACTIVE:%` user session from PostgreSQL, and attach `ROLE_PERMISSIONS_MANIFEST`.
    *   Add `authorize_mcp_session(user: User, dto: McpAuthorizeRequestDTO) -> McpAuthorizeResponseDTO` to validate and consume the challenge `jti`, handle `"DENY"` vs `"ALLOW"`, clear prior `MCP_ACTIVE:%` tokens on `tblm_user`, write `MCP_ACTIVE:<iat>:<exp>:<jti>` (`exp = iat + 86400`) to `user.vuser_token`, record `MCP_SESSION_AUTHORIZED` (or `MCP_SESSION_DENIED`) via `AuditLogService`, issue a 24-hour `mcp_access` JWT, and generate a short-lived OAuth authorization `code` if `redirect_uri` is present.
    *   Add `logout_mcp_session(actor_email: str | None = None) -> McpLogoutResponseDTO` to clear `MCP_ACTIVE:%` markers in `tblm_user`, record `MCP_SESSION_REVOKED` in `AuditLogService`, and return a new `/mcp-authorize?challenge=<jwt>&mode=switch` URL.
    *   Add `exchange_mcp_oauth_code(code: str, code_verifier: str | None) -> dict[str, Any]` to verify one-time OAuth codes and PKCE `S256`/`plain` challenges and return the 24-hour `mcp_access` token payload.

#### 6. `./backend/app/controller/AuthController.py` (Modify)

*   **Type / Scope:** FastAPI Authentication Router (`/api/v1/auth`).
*   **Rationale:** Exposes the HTTP endpoints consumed by the Next.js `/mcp-authorize` consent page and by OAuth 2.1 MCP clients.
*   **Proposed Changes:**
    *   Add `GET /api/v1/auth/mcp/challenge` returning `ApiResponse[McpChallengeInfoDTO]`.
    *   Add `POST /api/v1/auth/mcp/authorize` (protected by `Depends(get_current_user)`) returning `ApiResponse[McpAuthorizeResponseDTO]`.
    *   Add `POST /api/v1/auth/mcp/logout` returning `ApiResponse[McpLogoutResponseDTO]`.
    *   Add `GET /api/v1/auth/mcp/oauth/authorize` (redirects `HTTP 302` to Next.js `/mcp-authorize?challenge=<jwt>`), `POST /api/v1/auth/mcp/oauth/token` (OAuth 2.1 code exchange supporting JSON and form-urlencoded bodies), and `POST /api/v1/auth/mcp/oauth/register` (RFC 7591 Dynamic Client Registration).

#### 7. `./backend/app/main.py` (Modify)

*   **Type / Scope:** FastAPI Application Entrypoint.
*   **Rationale:** OAuth 2.1 MCP clients probe `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource` at the server root to discover the `/authorize`, `/token`, and `/register` endpoints.
*   **Proposed Changes:**
    *   Register `GET /.well-known/oauth-authorization-server` and `GET /.well-known/oauth-protected-resource` returning RFC 8414 and RFC 9728 metadata JSON pointing to `/api/v1/auth/mcp/oauth/authorize`, `/api/v1/auth/mcp/oauth/token`, and `/api/v1/auth/mcp/oauth/register`.

#### 8. `./frontend/src/constants/index.ts` (Modify)

*   **Type / Scope:** Frontend API Endpoint Constants.
*   **Rationale:** Registers the new backend MCP authentication endpoints for consumption by `authService`.
*   **Proposed Changes:**
    *   Add `AUTH_MCP_CHALLENGE: "/auth/mcp/challenge"`, `AUTH_MCP_AUTHORIZE: "/auth/mcp/authorize"`, and `AUTH_MCP_LOGOUT: "/auth/mcp/logout"` to `API_ENDPOINTS`.

#### 9. `./frontend/src/types/auth.ts` (Modify)

*   **Type / Scope:** Frontend TypeScript Interfaces.
*   **Rationale:** Provides strict typing for MCP challenge metadata, static role permissions, active session status, and consent decision responses.
*   **Proposed Changes:**
    *   Add TypeScript interfaces `McpPermissionItem`, `McpActiveSession`, `McpChallengeInfo`, `McpAuthorizeRequest`, `McpAuthorizeResponse`, and `McpLogoutResponse`.

#### 10. `./frontend/src/services/authService.ts` (Modify)

*   **Type / Scope:** Frontend Authentication API Service.
*   **Rationale:** Exposes typed client methods for `/mcp-authorize` to inspect challenges, submit **Allow** / **Deny** consent decisions, and revoke sessions.
*   **Proposed Changes:**
    *   Add `getMcpChallenge(challenge?: string): Promise<McpChallengeInfo>`, `authorizeMcpSession(payload: McpAuthorizeRequest): Promise<McpAuthorizeResponse>`, and `logoutMcpSession(): Promise<McpLogoutResponse>`.

#### 11. `./frontend/src/utils/rbac.ts` (Modify)

*   **Type / Scope:** Frontend Client-Side Route Access Matrix.
*   **Rationale:** Ensures `/mcp-authorize` is permitted for all roles (`ADMIN`, `HR`, `INTERVIEWER`) if `isRouteAllowedForRole` is evaluated on that pathname.
*   **Proposed Changes:**
    *   Allow `cleanPath.startsWith("/mcp-authorize")` for both `HR` and `INTERVIEWER` in `isRouteAllowedForRole`.

#### 12. `./frontend/src/app/[locale]/(full-width-pages)/mcp-authorize/page.tsx` (Create)

*   **Type / Scope:** Next.js App Router Page Component (Canva-Modeled MCP Consent Screen).
*   **Rationale:** Provides the browser UI where operators sign in, switch between `HR`, `ADMIN`, and `INTERVIEWER` accounts, inspect the static role permission checklist, and approve or deny 24-hour MCP access.
*   **Proposed Changes:**
    *   Read `?challenge=` and `?mode=` query parameters via `useSearchParams()` and fetch challenge metadata and role permission manifests via `authService.getMcpChallenge(challenge)`.
    *   Render the Canva-modeled centered card with dark/light mode support:
        *   Brand header + MCP connection badge.
        *   Signed-in user identity bar (`user.name`, `user.email`, role badge) with **"Switch accounts"** button.
        *   Inline login and 1-click demo user switcher (`HR Lead`, `Budi Santoso - Interviewer`, `IT Admin - Auditor`) when unauthenticated or when switching accounts.
        *   Static permission and restriction checklist dynamically reflecting the currently selected user's role (`HR`, `ADMIN`, or `INTERVIEWER`).
        *   **Allow Access (24 Hours)** and **Cancel** buttons calling `authService.authorizeMcpSession({ challenge, decision })`.
        *   Post-consent state that redirects to `redirect_url` if present or displays the active 24-hour session confirmation and instructions to return to the AI agent.

#### 13. `./backend/tests/unit/test_mcp_tools.py` (Modify)

*   **Type / Scope:** Backend MCP Unit and Integration Test Suite.
*   **Rationale:** Validates all new MCP authentication, 24-hour TTL expiration, role switching (`HR`, `ADMIN`, `INTERVIEWER`), challenge replay protection, and OAuth 2.1 endpoints while ensuring all existing tests continue to pass.
*   **Proposed Changes:**
    *   Keep `test_mcp_primitives_discovery` and `test_mcp_rbac_guard_resolution` passing under default test fallback.
    *   Add unit and integration tests for:
        *   Unauthenticated tool call under `_ENFORCE_MCP_AUTH_IN_TESTS=True` returning `401_MCP_AUTH_REQUIRED` with a valid `/mcp-authorize?challenge=` URL.
        *   `GET /api/v1/auth/mcp/challenge` and `POST /api/v1/auth/mcp/authorize` binding `HR`, `INTERVIEWER`, and `ADMIN` users in `tblm_user.vuser_token` for 24 hours.
        *   Role enforcement when bound as `INTERVIEWER` (salary masked in `get_candidate_profile`, `403_MCP_PERMISSION_DENIED` on `draft_action_plan`, `approve_action_plan`, and `record_interview_decision`).
        *   24-hour TTL expiration detection in `verify_caller_rbac` (simulating `exp < now_epoch` in `tblm_user.vuser_token` and verifying re-issuance of a new login challenge URL).
        *   Challenge replay rejection (re-submitting a consumed `challenge` JWT fails with `401`).
        *   `get_mcp_session_status` and `switch_or_logout_mcp_session` MCP tool execution.
        *   OAuth 2.1 discovery (`/.well-known/oauth-authorization-server`), `/oauth/authorize` redirect, and `/oauth/token` PKCE `S256` exchange.

### Verification Plan

*   **Backend Unit & Integration Tests:**
    ```bash
    cd backend
    uv run pytest
    uv run pytest tests/unit/test_mcp_tools.py -v
    ```
*   **Backend Static Analysis & Linting:**
    ```bash
    cd backend
    uv run ruff check .
    ```
*   **Frontend Linting & Production Build Verification:**
    ```bash
    cd frontend
    pnpm lint
    pnpm build
    ```
*   **End-to-End Manual & Agent Verification Criteria:**
    1.  Invoke any MCP tool from an unauthenticated session (with pytest fallback disabled) and verify the tool returns `401_MCP_AUTH_REQUIRED` with a clickable `http://localhost:3000/mcp-authorize?challenge=...` URL.
    2.  Open the URL in a browser, switch between `HR`, `INTERVIEWER`, and `ADMIN` on the Canva-style card, verify the static permission list updates per role, and click **Allow Access (24h)**.
    3.  Verify `tblm_user.vuser_token` contains `MCP_ACTIVE:<iat>:<exp>:<jti>` and `tblt_audit_log` records `MCP_SESSION_AUTHORIZED`.
    4.  Invoke `get_mcp_session_status`, `get_candidate_profile`, and `draft_action_plan` from the MCP client to confirm role-scoped behavior across both `/mcp` (SSE) and `stdio`.
    5.  Invoke `switch_or_logout_mcp_session` in chat and confirm the session is revoked and a fresh `/mcp-authorize` link is returned.

--------------------------------------------------------------------------------

<!-- Provenance: Indicates initial structural drafting via EGM. -->

*Drafted with EGM*
