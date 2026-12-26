import { useCallback, useEffect, useState } from "react";
import type { CreateSessionRequest, Session } from "../types/session";
import * as sessionsApi from "../api/sessions";
import { removeSessionTitle } from "../lib/session-titles";
import type { ModelChoice } from "./use-chat-runtime";

const ACTIVE_SESSION_KEY = "minimal-agent.active-session";
const SESSION_PATH = /^\/session\/([^/]+)\/?$/;

function sessionInUrl(): string | null {
  const match = SESSION_PATH.exec(window.location.pathname);
  return match ? decodeURIComponent(match[1]) : null;
}

/** Show the session in the address bar, as /session/<id>. Switching from
 *  one session to another adds a history entry, so Back returns to the one
 *  before; showing the first session or clearing it doesn't. */
function showSessionInUrl(sessionId: string | null) {
  const current = sessionInUrl();
  if (current === sessionId) return;
  const path = sessionId ? `/session/${encodeURIComponent(sessionId)}` : "/";
  if (current && sessionId) {
    window.history.pushState(null, "", path);
  } else {
    window.history.replaceState(null, "", path);
  }
}

interface UseSessionsReturn {
  sessions: Session[];
  activeSession: Session | null;
  isLoading: boolean;
  error: string | null;
  createSession: (req: CreateSessionRequest) => Promise<Session>;
  selectSession: (sessionId: string) => void;
  removeSession: (sessionId: string) => Promise<void>;
  /** Show a session on the model a message just switched it to, without
   *  reloading the list. */
  setSessionModel: (sessionId: string, choice: ModelChoice) => void;
  refresh: () => Promise<void>;
}

export function useSessions(): UseSessionsReturn {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(
    () => sessionInUrl() ?? localStorage.getItem(ACTIVE_SESSION_KEY),
  );
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Survive page refreshes: remember the selection across visits.
  useEffect(() => {
    showSessionInUrl(activeSessionId);
    if (activeSessionId) {
      localStorage.setItem(ACTIVE_SESSION_KEY, activeSessionId);
    } else {
      localStorage.removeItem(ACTIVE_SESSION_KEY);
    }
  }, [activeSessionId]);

  useEffect(() => {
    const followUrl = () => setActiveSessionId(sessionInUrl());
    window.addEventListener("popstate", followUrl);
    return () => window.removeEventListener("popstate", followUrl);
  }, []);

  const activeSession =
    sessions.find((s) => s.session_id === activeSessionId) ?? null;

  const refresh = useCallback(async () => {
    try {
      setError(null);
      const list = await sessionsApi.listSessions();
      setSessions(list);
      // Drop a restored selection that no longer exists server-side.
      setActiveSessionId((prev) =>
        prev && list.some((s) => s.session_id === prev) ? prev : null,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load sessions");
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const createSession = useCallback(
    async (req: CreateSessionRequest): Promise<Session> => {
      const session = await sessionsApi.createSession(req);
      setSessions((prev) => [session, ...prev]);
      setActiveSessionId(session.session_id);
      return session;
    },
    [],
  );

  const selectSession = useCallback((sessionId: string) => {
    setActiveSessionId(sessionId);
  }, []);

  const removeSession = useCallback(
    async (sessionId: string) => {
      await sessionsApi.deleteSession(sessionId);
      setSessions((prev) =>
        prev.filter((s) => s.session_id !== sessionId),
      );
      removeSessionTitle(sessionId);
      if (activeSessionId === sessionId) {
        setActiveSessionId(null);
      }
    },
    [activeSessionId],
  );

  const setSessionModel = useCallback(
    (sessionId: string, choice: ModelChoice) => {
      setSessions((prev) =>
        prev.map((s) => (s.session_id === sessionId ? { ...s, ...choice } : s)),
      );
    },
    [],
  );

  return {
    sessions,
    activeSession,
    isLoading,
    error,
    createSession,
    selectSession,
    removeSession,
    setSessionModel,
    refresh,
  };
}
