"use client";

import Button from "@/components/ui/button/Button";
import { useAuth } from "@/context/AuthContext";
import { useRouter } from "@/i18n/navigation";
import { CheckLineIcon, UserCircleIcon } from "@/icons";
import { authService } from "@/services/authService";
import type { McpChallengeInfo, McpPermissionItem, UserProfile } from "@/types/auth";
import { useSearchParams } from "next/navigation";
import React, { Suspense, useEffect, useMemo, useState } from "react";

const ROLE_PERMISSIONS: Record<string, McpPermissionItem[]> = {
  HR: [
    {
      id: "contacts_read",
      category: "Directory",
      label: "Read contacts & interviewer directory",
      description: "Search internal interviewer directory and department contacts",
      granted: true,
    },
    {
      id: "calendar_check",
      category: "Scheduling",
      label: "Check cross-timezone calendar availability & slot conflicts",
      description: "Inspect calendar matrix, 15-minute buffers, and Friday prayer blackouts",
      granted: true,
    },
    {
      id: "action_plans_manage",
      category: "Orchestration",
      label: "Draft interview action plans & triage candidate negotiation replies",
      description: "Generate multi-round scheduling triage and propose calendar bookings",
      granted: true,
    },
    {
      id: "transcripts_read",
      category: "Interviews",
      label: "Review candidate ATS profiles & interview transcripts",
      description: "Inspect candidate applications and verbatim interview quote citations",
      granted: true,
    },
    {
      id: "decisions_record",
      category: "Decisions",
      label: "Advance, hold, or reject candidate interview decisions",
      description: "Submit final hiring decisions with mandatory HR accountability audit logging",
      granted: true,
    },
  ],
  INTERVIEWER: [
    {
      id: "calendar_view",
      category: "Scheduling",
      label: "View interviewer calendar schedule & slot availability",
      description: "Inspect assigned interview slots and team availability",
      granted: true,
    },
    {
      id: "transcripts_read",
      category: "Interviews",
      label: "Read assigned interview transcripts and quote citations",
      description: "Verify candidate responses and competency question transcripts",
      granted: true,
    },
    {
      id: "rubrics_score",
      category: "Assessment",
      label: "Record interview rubric scores and candidate feedback",
      description: "Submit competency evaluation scores and interview observations",
      granted: true,
    },
    {
      id: "salary_locked",
      category: "Compliance",
      label: "Confidential salary fields masked for compliance",
      description: "Candidate expected salary is locked and hidden from interviewer view",
      granted: true,
    },
    {
      id: "plans_gated",
      category: "Governance",
      label: "Action plan approval restricted to HR lead",
      description: "Interviewer cannot execute or approve calendar write operations",
      granted: true,
    },
  ],
  ADMIN: [
    {
      id: "admin_all",
      category: "Administration",
      label: "Full administrative access & system log inspection",
      description: "Complete access across all system controllers, services, and MCP tools",
      granted: true,
    },
    {
      id: "audit_verify",
      category: "Audit",
      label: "Verify immutable SHA-256 hash chains & evidence integrity",
      description: "Audit trail inspection, forensic verification, and tampering detection",
      granted: true,
    },
    {
      id: "policies_manage",
      category: "Policy",
      label: "Manage operational rules, Friday prayer blackouts & national holidays",
      description: "Configure office working hours, timezone policies, and collective leave",
      granted: true,
    },
    {
      id: "all_roles_tools",
      category: "Tools",
      label: "Execute all HR and Interviewer tools without role restrictions",
      description: "Run triage, scheduling, transcription analysis, and decision workflows",
      granted: true,
    },
  ],
};

function McpAuthorizeContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user: authUser, login } = useAuth();

  const [challenge, setChallenge] = useState<string>(() => searchParams.get("challenge") || "");
  const [challengeInfo, setChallengeInfo] = useState<McpChallengeInfo | null>(null);
  const [demoUsers, setDemoUsers] = useState<UserProfile[]>([]);
  const [selectedUser, setSelectedUser] = useState<UserProfile | null>(null);
  const [isSwitching, setIsSwitching] = useState<boolean>(false);

  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [statusState, setStatusState] = useState<"idle" | "authorized" | "denied" | "error">("idle");
  const [statusMessage, setStatusMessage] = useState<string>("");

  // Fetch demo users and challenge details
  useEffect(() => {
    let isMounted = true;

    async function loadData() {
      setIsLoading(true);
      setStatusMessage("");
      try {
        const users = await authService.listDemoUsers();
        if (isMounted) {
          setDemoUsers(users);
        }

        // Default selected user to current authenticated user or first HR
        const defaultUser =
          authUser ||
          users.find((u) => u.role === "HR") ||
          users[0] ||
          null;
        if (isMounted) {
          setSelectedUser(defaultUser);
        }

        // If challenge provided in URL, inspect it; otherwise request a fresh challenge
        let info: McpChallengeInfo;
        if (challenge) {
          info = await authService.inspectMcpChallenge(challenge);
        } else {
          info = await authService.getMcpChallenge("Heketon AI Connector");
          if (isMounted) {
            setChallenge(info.challenge);
          }
        }
        if (isMounted) {
          setChallengeInfo(info);
        }
      } catch (err: unknown) {
        if (isMounted) {
          setStatusState("error");
          const msg =
            err instanceof Error ? err.message : "Failed to load MCP challenge verification details.";
          setStatusMessage(msg);
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadData();

    return () => {
      isMounted = false;
    };
  }, [challenge, authUser]);

  const activeRole = selectedUser?.role || "HR";
  const permissions = useMemo(() => {
    return ROLE_PERMISSIONS[activeRole] || ROLE_PERMISSIONS.HR;
  }, [activeRole]);

  const handleSelectUser = async (u: UserProfile) => {
    setSelectedUser(u);
    setIsSwitching(false);
    // If user selected differs from session, login to ensure backend token matches
    try {
      await login({ username: u.username, password: "password123" });
    } catch {
      // In demo mode, continue even if background re-login uses mock credentials
    }
  };

  const handleAllow = async () => {
    if (!challenge) {
      setStatusState("error");
      setStatusMessage("Missing challenge token. Please request a new challenge from your AI agent.");
      return;
    }

    setIsSubmitting(true);
    setStatusMessage("");

    try {
      // Ensure backend session matches selected user
      if (selectedUser) {
        try {
          await login({ username: selectedUser.username, password: "password123" });
        } catch {
          // Fallback to active demo role
        }
      }

      const res = await authService.authorizeMcpSession({
        challenge,
        target_role: selectedUser?.role || "HR",
      });

      setStatusState("authorized");
      setStatusMessage(res.message);

      // Check if OAuth redirect_uri is specified in query
      if (typeof window !== "undefined") {
        const urlParams = new URLSearchParams(window.location.search);
        const redirectUri = urlParams.get("redirect_uri");
        const state = urlParams.get("state");
        if (redirectUri) {
          const sep = redirectUri.includes("?") ? "&" : "?";
          const target = `${redirectUri}${sep}code=${encodeURIComponent(challenge)}${state ? `&state=${encodeURIComponent(state)}` : ""}`;
          setTimeout(() => {
            // eslint-disable-next-line @next/next/no-location-assign-relative-destination
            window.location.assign(target);
          }, 1500);
        }
      }
    } catch (err: unknown) {
      setStatusState("error");
      const msg =
        err instanceof Error ? err.message : "Authorization failed. Please try generating a fresh challenge.";
      setStatusMessage(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDeny = async () => {
    setIsSubmitting(true);
    try {
      await authService.logoutMcpSession();
      setStatusState("denied");
      setStatusMessage("Access denied. The AI agent will remain in unauthenticated mode.");
    } catch (err: unknown) {
      setStatusState("denied");
      const msg = err instanceof Error ? err.message : "Access denied.";
      setStatusMessage(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleRequestNewChallenge = async () => {
    setIsLoading(true);
    setStatusState("idle");
    setStatusMessage("");
    try {
      const info = await authService.getMcpChallenge("Heketon AI Connector");
      setChallenge(info.challenge);
      setChallengeInfo(info);
      router.replace(`/mcp-authorize?challenge=${info.challenge}`);
    } catch (err: unknown) {
      setStatusState("error");
      const msg = err instanceof Error ? err.message : "Could not request new challenge.";
      setStatusMessage(msg);
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="min-h-screen w-full flex items-center justify-center p-4 sm:p-6 bg-gray-50 dark:bg-gray-950 font-sans">
      <div className="w-full max-w-lg bg-white dark:bg-gray-900 rounded-3xl border border-gray-200/80 dark:border-gray-800 shadow-2xl p-6 sm:p-8 space-y-6 transition-all duration-300">
        {/* Brand Connector Badge */}
        <div className="flex flex-col items-center text-center space-y-3">
          <div className="w-16 h-16 rounded-full bg-gradient-to-tr from-brand-600 via-indigo-600 to-cyan-500 flex items-center justify-center shadow-lg shadow-brand-500/20 text-white font-extrabold text-2xl tracking-tight">
            H
          </div>

          <h1 className="text-xl sm:text-2xl font-bold text-gray-900 dark:text-white tracking-tight">
            Heketon AI Connector would like access to your account
          </h1>

          {/* Account Identifier & Switcher */}
          <div className="relative inline-flex items-center gap-2 text-sm text-gray-600 dark:text-gray-300 bg-gray-100/80 dark:bg-gray-800/80 px-3.5 py-1.5 rounded-full border border-gray-200 dark:border-gray-700">
            <UserCircleIcon className="w-4 h-4 text-brand-500 flex-shrink-0" />
            <span className="font-medium text-gray-900 dark:text-white truncate max-w-[200px]">
              {selectedUser ? selectedUser.email : "Not signed in"}
            </span>
            <span className="text-xs text-brand-600 dark:text-brand-400 font-semibold uppercase bg-brand-50 dark:bg-brand-950/40 px-1.5 py-0.5 rounded">
              {selectedUser?.role || "HR"}
            </span>
            <button
              type="button"
              onClick={() => setIsSwitching(!isSwitching)}
              className="text-xs text-brand-500 hover:text-brand-600 underline font-semibold ml-1 cursor-pointer transition-colors"
            >
              {isSwitching ? "Close" : "Switch accounts"}
            </button>
          </div>

          {/* Inline Account Switcher Dropdown */}
          {isSwitching && (
            <div className="w-full mt-3 p-3 bg-gray-50 dark:bg-gray-800/60 rounded-2xl border border-gray-200 dark:border-gray-700 text-start space-y-2 animate-in fade-in zoom-in-95 duration-150">
              <div className="text-xs font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wider px-1">
                Select Demo Account:
              </div>
              <div className="space-y-1.5">
                {demoUsers.map((u) => {
                  const isCur = selectedUser?.id === u.id;
                  return (
                    <button
                      key={u.id}
                      type="button"
                      onClick={() => handleSelectUser(u)}
                      className={`w-full flex items-center justify-between p-2.5 rounded-xl text-xs transition-all cursor-pointer ${
                        isCur
                          ? "bg-brand-500 text-white font-semibold shadow-sm"
                          : "hover:bg-gray-200/70 dark:hover:bg-gray-700/60 text-gray-800 dark:text-gray-200"
                      }`}
                    >
                      <div className="flex flex-col text-start">
                        <span className="font-semibold">{u.name}</span>
                        <span className={`text-[11px] ${isCur ? "text-brand-100" : "text-gray-500 dark:text-gray-400"}`}>
                          {u.email}
                        </span>
                      </div>
                      <span
                        className={`text-[10px] uppercase font-bold px-2 py-0.5 rounded ${
                          isCur
                            ? "bg-white/20 text-white"
                            : "bg-gray-200 dark:bg-gray-700 text-gray-700 dark:text-gray-300"
                        }`}
                      >
                        {u.role}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        {/* Status Messages */}
        {statusState === "error" && (
          <div className="rounded-2xl border border-error-200 bg-error-50/90 dark:border-error-800 dark:bg-error-950/40 p-4 text-xs text-error-700 dark:text-error-300 space-y-2">
            <div className="font-semibold flex items-center gap-1.5">
              <span>⚠️</span>
              <span>{statusMessage || "Challenge verification failed or expired."}</span>
            </div>
            <p className="text-[11px] text-error-600 dark:text-error-400">
              Challenge tokens expire after 10 minutes and can only be used once to prevent replay attacks.
            </p>
            <Button
              size="sm"
              variant="outline"
              onClick={handleRequestNewChallenge}
              className="mt-2 w-full text-xs"
            >
              Generate Fresh Challenge Token
            </Button>
          </div>
        )}

        {statusState === "authorized" && (
          <div className="rounded-2xl border border-success-200 bg-success-50 dark:border-success-800 dark:bg-success-950/40 p-5 text-center space-y-3">
            <div className="w-12 h-12 bg-success-500 text-white rounded-full flex items-center justify-center mx-auto shadow-md">
              <CheckLineIcon className="w-6 h-6 stroke-[3]" />
            </div>
            <h2 className="text-base font-bold text-gray-900 dark:text-white">
              Access Granted!
            </h2>
            <p className="text-xs text-gray-600 dark:text-gray-300">
              Heketon MCP server is authorized for <strong>{selectedUser?.name}</strong> (
              <span className="font-semibold text-brand-600 dark:text-brand-400">{activeRole}</span>) for the next 24 hours.
            </p>
            <p className="text-[11px] text-gray-500 dark:text-gray-400">
              You can safely switch back to your AI agent chat window (Tencent WorkBuddy, Claude Code, AGY, or Codex) now.
            </p>
          </div>
        )}

        {statusState === "denied" && (
          <div className="rounded-2xl border border-gray-200 bg-gray-50 dark:border-gray-800 dark:bg-gray-800/40 p-5 text-center space-y-3">
            <h2 className="text-base font-bold text-gray-900 dark:text-white">
              Access Denied
            </h2>
            <p className="text-xs text-gray-600 dark:text-gray-300">
              You have rejected MCP access. The AI agent will remain in unauthenticated mode and will not be able to execute privileged tools.
            </p>
            <Button
              size="sm"
              variant="primary"
              onClick={handleRequestNewChallenge}
              className="mt-2 w-full text-xs"
            >
              Authorize Again
            </Button>
          </div>
        )}

        {/* Canva-Style Permission Checklist */}
        {statusState === "idle" && (
          <div className="space-y-4 pt-1">
            <h3 className="text-xs font-semibold text-gray-800 dark:text-gray-200 tracking-wide uppercase">
              This will allow Heketon AI Connector to:
            </h3>

            <div className="space-y-3">
              {permissions.map((perm) => (
                <div key={perm.id} className="flex items-start gap-3">
                  <div className="w-5 h-5 rounded-full bg-brand-50 dark:bg-brand-950/60 text-brand-600 dark:text-brand-400 flex items-center justify-center flex-shrink-0 mt-0.5 border border-brand-200 dark:border-brand-800">
                    <CheckLineIcon className="w-3.5 h-3.5 stroke-[2.5]" />
                  </div>
                  <div className="flex-1 text-xs">
                    <p className="font-medium text-gray-800 dark:text-gray-100">
                      {perm.label}
                    </p>
                    <p className="text-[11px] text-gray-500 dark:text-gray-400 mt-0.5">
                      {perm.description}
                    </p>
                  </div>
                </div>
              ))}
            </div>

            {/* Session Expiration & Security Banner */}
            <div className="rounded-xl bg-gray-50 dark:bg-gray-800/40 border border-gray-200/60 dark:border-gray-800 p-3 text-[11px] text-gray-500 dark:text-gray-400 flex items-center justify-between">
              <span>Client: <strong>{challengeInfo?.agent_client || "FastMCP Agent"}</strong></span>
              <span>Session: <strong>24h Lifetime</strong></span>
            </div>

            {/* Allow / Deny Action Controls */}
            <div className="pt-3 space-y-2.5">
              <Button
                variant="primary"
                size="lg"
                onClick={handleAllow}
                disabled={isLoading || isSubmitting}
                isLoading={isSubmitting}
                className="w-full text-sm font-semibold justify-center py-3 rounded-xl shadow-md"
              >
                Allow
              </Button>

              <Button
                variant="secondary"
                size="md"
                onClick={handleDeny}
                disabled={isLoading || isSubmitting}
                className="w-full text-xs font-medium justify-center py-2.5 rounded-xl border border-gray-200 dark:border-gray-700"
              >
                Cancel
              </Button>
            </div>
          </div>
        )}

        {/* Footer Note */}
        <div className="text-center pt-2">
          <p className="text-[11px] text-gray-400 dark:text-gray-500">
            Heketon Office Agent &bull; Tencent Cloud Hackathon Indonesia 2026
          </p>
        </div>
      </div>
    </div>
  );
}

export default function McpAuthorizePage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen flex items-center justify-center bg-gray-50 dark:bg-gray-950 text-sm text-gray-500">
          Loading MCP authorization...
        </div>
      }
    >
      <McpAuthorizeContent />
    </Suspense>
  );
}
