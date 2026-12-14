import type {
  AutonomousArtifactsResponse,
  AutonomousCommitsResponse,
  AutonomousEventEnvelope,
  AutonomousRunSnapshot,
  StartAutonomousRunPayload,
} from "@/types/autonomous";

async function parseJsonOrThrow<T>(res: Response, fallbackMsg: string): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data?.error || data?.detail || fallbackMsg);
  }
  return data as T;
}

export async function listAutonomousRuns(limit = 20): Promise<AutonomousRunSnapshot[]> {
  const res = await fetch(`/api/autonomous/runs?limit=${limit}`, { cache: "no-store" });
  const data = await parseJsonOrThrow<{ runs?: AutonomousRunSnapshot[] }>(
    res,
    "Failed to load autonomous runs."
  );
  return data.runs ?? [];
}

export async function startAutonomousRun(
  payload: StartAutonomousRunPayload
): Promise<AutonomousRunSnapshot> {
  const res = await fetch("/api/autonomous/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ origin: "dashboard", ...payload }),
    cache: "no-store",
  });
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(
    res,
    "Failed to launch autonomous sandbox run."
  );
  return data.run;
}

export async function getAutonomousRunDetail(
  runId: string,
  afterSeq = 0
): Promise<{ run: AutonomousRunSnapshot; events: AutonomousEventEnvelope[] }> {
  const res = await fetch(
    `/api/autonomous/runs/${encodeURIComponent(runId)}?after_seq=${afterSeq}`,
    { cache: "no-store" }
  );
  return parseJsonOrThrow<{ run: AutonomousRunSnapshot; events: AutonomousEventEnvelope[] }>(
    res,
    "Failed to fetch autonomous run snapshot."
  );
}

export async function pauseAutonomousRun(
  runId: string,
  reason = "owner_inspect"
): Promise<AutonomousRunSnapshot> {
  const res = await fetch(`/api/autonomous/runs/${encodeURIComponent(runId)}/pause`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
    cache: "no-store",
  });
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(res, "Failed to pause run.");
  return data.run;
}

export async function resumeAutonomousRun(
  runId: string,
  extendMinutes?: number
): Promise<AutonomousRunSnapshot> {
  const res = await fetch(`/api/autonomous/runs/${encodeURIComponent(runId)}/resume`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(extendMinutes ? { extend_minutes: extendMinutes } : {}),
    cache: "no-store",
  });
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(res, "Failed to resume run.");
  return data.run;
}

export async function stopAutonomousRun(
  runId: string,
  cleanupWorktree = false
): Promise<AutonomousRunSnapshot> {
  const res = await fetch(`/api/autonomous/runs/${encodeURIComponent(runId)}/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cleanup_worktree: cleanupWorktree }),
    cache: "no-store",
  });
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(res, "Failed to stop run.");
  return data.run;
}

export async function rollbackAutonomousRun(
  runId: string,
  targetCommit = "base",
  reason = "owner_manual"
): Promise<AutonomousRunSnapshot> {
  const res = await fetch(`/api/autonomous/runs/${encodeURIComponent(runId)}/rollback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_commit: targetCommit, reason }),
    cache: "no-store",
  });
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(
    res,
    "Failed to roll back autonomous branch."
  );
  return data.run;
}

export async function fetchAutonomousRunCommits(
  runId: string,
  options: { includeDiff?: boolean; commit?: string } = {}
): Promise<AutonomousCommitsResponse> {
  const qs = new URLSearchParams();
  if (options.includeDiff) qs.set("include_diff", "true");
  if (options.commit) qs.set("commit", options.commit);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const res = await fetch(`/api/autonomous/runs/${encodeURIComponent(runId)}/commits${suffix}`, {
    cache: "no-store",
  });
  return parseJsonOrThrow<AutonomousCommitsResponse>(res, "Failed to load isolated branch commits.");
}

export async function approveAutonomousGate(
  runId: string,
  gateId: string,
  decision: "approve" | "deny",
  note?: string
): Promise<AutonomousRunSnapshot> {
  const res = await fetch(
    `/api/autonomous/runs/${encodeURIComponent(runId)}/approve/${encodeURIComponent(gateId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, note }),
      cache: "no-store",
    }
  );
  const data = await parseJsonOrThrow<{ run: AutonomousRunSnapshot }>(
    res,
    "Failed to resolve PolicyGate decision."
  );
  return data.run;
}


export async function fetchAutonomousArtifacts(limit = 20): Promise<AutonomousArtifactsResponse> {
  const res = await fetch(`/api/autonomous/artifacts?limit=${limit}`, { cache: "no-store" });
  return parseJsonOrThrow<AutonomousArtifactsResponse>(
    res,
    "Failed to load autonomous missions and benchmark artifacts."
  );
}
