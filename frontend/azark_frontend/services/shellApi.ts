import { bffFetch } from "@/lib/bff/clientFetch";
import type {
  CreateShellSessionPayload,
  ShellSessionInfo,
  ShellStatusResponse,
  ShellWsHandshakeResponse,
} from "@/types/shell";

export async function fetchShellStatus(): Promise<ShellStatusResponse> {
  return bffFetch<ShellStatusResponse>("/api/shell/status", { method: "GET" });
}

export async function fetchShellSessions(): Promise<ShellSessionInfo[]> {
  const data = await bffFetch<{ sessions: ShellSessionInfo[] }>("/api/shell/sessions", {
    method: "GET",
  });
  return Array.isArray(data.sessions) ? data.sessions : [];
}

export async function createShellSession(
  payload: CreateShellSessionPayload
): Promise<ShellSessionInfo> {
  const data = await bffFetch<{ session: ShellSessionInfo }>("/api/shell/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return data.session;
}

export async function terminateShellSession(sessionId: string): Promise<ShellSessionInfo> {
  const data = await bffFetch<{ session: ShellSessionInfo }>(
    `/api/shell/sessions/${encodeURIComponent(sessionId)}`,
    { method: "DELETE" }
  );
  return data.session;
}

export async function requestShellWsHandshake(
  sessionId: string
): Promise<ShellWsHandshakeResponse> {
  return bffFetch<ShellWsHandshakeResponse>("/api/shell/handshake", {
    method: "POST",
    body: JSON.stringify({ session_id: sessionId }),
  });
}
