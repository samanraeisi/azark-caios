"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  GitBranch,
  Palette,
  Rocket,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { cn } from "@/lib/ui/cn";
import {
  approveRedesignRun,
  buildRedesignTimeline,
  fetchRedesignCatalog,
  fetchRedesignRuns,
  isPendingOwnerApproval,
  rollbackRedesignRun,
  startRedesignRun,
  type NormalizedRedesignCatalog,
  type NormalizedRedesignRun,
} from "@/lib/redesign/client";

export interface FrontendRedesignStudioProps {
  defaultTargetSlice?: string;
  pollIntervalMs?: number;
}

const TERMINAL_STATUSES = new Set([
  "COMPLETED",
  "APPROVED",
  "ROLLED_BACK",
  "FAILED",
  "ERROR",
  "CANCELLED",
]);

function ReadinessChip({
  label,
  ready,
  detail,
}: {
  label: string;
  ready: boolean | null;
  detail: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px]",
        ready
          ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-200"
          : "border-amber-400/25 bg-amber-400/10 text-amber-200"
      )}
      title={detail}
    >
      <span aria-hidden="true">{ready ? "OK" : "—"}</span>
      {label}: {detail}
    </span>
  );
}

export default function FrontendRedesignStudio({
  defaultTargetSlice = "components/overview",
  pollIntervalMs = 3000,
}: FrontendRedesignStudioProps) {
  const [catalog, setCatalog] = useState<NormalizedRedesignCatalog | null>(null);
  const [targetSlice, setTargetSlice] = useState(defaultTargetSlice);
  const [goal, setGoal] = useState("");
  const [run, setRun] = useState<NormalizedRedesignRun | null>(null);
  const [busy, setBusy] = useState<"launch" | "approve" | "rollback" | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const runIdRef = useRef<string>("");

  const loadCatalog = useCallback(async () => {
    try {
      setCatalog(await fetchRedesignCatalog());
    } catch (err) {
      setCatalog({
        designMdPresent: false,
        agentsMdPresent: false,
        skills: [],
        maxActiveSkills: 3,
        mcpReady: false,
        mcpTools: [],
        ready: false,
        hasError: true,
      });
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : "Redesign catalog unavailable.",
      });
    }
  }, []);

  const loadLatestRun = useCallback(async () => {
    try {
      const runs = await fetchRedesignRuns();
      const currentId = runIdRef.current;
      const next =
        runs.find((candidate) => candidate.runId === currentId) ??
        runs.find((candidate) => !TERMINAL_STATUSES.has(candidate.status)) ??
        runs[0] ??
        null;
      if (next) {
        runIdRef.current = next.runId;
        setRun(next);
      }
    } catch {
      // Polling is best-effort; the session-expired flow handles 401s.
    }
  }, []);

  useEffect(() => {
    void loadCatalog();
    void loadLatestRun();
  }, [loadCatalog, loadLatestRun]);

  const runIsLive = Boolean(run && !TERMINAL_STATUSES.has(run.status));
  useEffect(() => {
    if (!runIsLive) return;
    const timer = setInterval(() => void loadLatestRun(), Math.max(1000, pollIntervalMs));
    return () => clearInterval(timer);
  }, [loadLatestRun, pollIntervalMs, runIsLive]);

  const handleLaunch = async () => {
    const target = targetSlice.trim();
    if (!target || busy) return;
    setBusy("launch");
    setNotice(null);
    try {
      const next = await startRedesignRun({ targetSlice: target, goal: goal.trim() || undefined });
      runIdRef.current = next.runId;
      setRun(next);
      setNotice({ tone: "success", text: `Redesign run started for ${target}.` });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : "Failed to start redesign run.",
      });
    } finally {
      setBusy(null);
    }
  };

  const handleApprove = async () => {
    if (!run?.runId || busy) return;
    setBusy("approve");
    setNotice(null);
    try {
      const next = await approveRedesignRun(run.runId);
      runIdRef.current = next.runId || run.runId;
      setRun(next);
      setNotice({ tone: "success", text: "Redesign package approved." });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : "Approval failed.",
      });
    } finally {
      setBusy(null);
    }
  };

  const handleRollback = async () => {
    if (!run?.runId || busy) return;
    setBusy("rollback");
    setNotice(null);
    try {
      const next = await rollbackRedesignRun(run.runId);
      runIdRef.current = next.runId || run.runId;
      setRun(next);
      setNotice({ tone: "success", text: "Rollback completed to a clean state." });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : "Rollback failed.",
      });
    } finally {
      setBusy(null);
    }
  };

  const timeline = run ? buildRedesignTimeline(run.events) : [];
  const reachedStage = timeline.filter((stage) => stage.status === "complete").length;
  const pendingApproval = isPendingOwnerApproval(run);

  return (
    <section
      aria-labelledby="redesign-studio-title"
      aria-live="polite"
      className="rounded-xl border border-white/10 bg-[#121214] p-3 text-ink-primary"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Palette className="h-4 w-4 text-emerald-300" aria-hidden="true" />
          <h2 id="redesign-studio-title" className="text-sm font-semibold">
            Frontend Redesign Studio
          </h2>
          <span className="rounded-full border border-cyan-400/25 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[9px] text-cyan-200">
            dry-run · isolated worktree
          </span>
        </div>
        <span className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-muted">
          <Sparkles className="h-3 w-3" aria-hidden="true" />
          1-click · owner-gated
        </span>
      </div>

      {/* Readiness strip */}
      <div className="mt-3 flex flex-wrap items-center gap-1.5" aria-label="Redesign readiness">
        {!catalog ? (
          <span role="status" className="font-mono text-[10px] text-ink-muted">
            Loading readiness…
          </span>
        ) : catalog.hasError ? (
          <span className="inline-flex items-center gap-1 font-mono text-[10px] text-amber-300">
            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
            Catalog unavailable (degraded)
          </span>
        ) : (
          <>
            <ReadinessChip label="DESIGN.md" ready={catalog.designMdPresent} detail={catalog.designMdPresent ? "present" : "missing"} />
            <ReadinessChip label="AGENTS.md" ready={catalog.agentsMdPresent} detail={catalog.agentsMdPresent ? "present" : "missing"} />
            <ReadinessChip
              label="Phase skills"
              ready={catalog.skills.length > 0}
              detail={`${catalog.skills.length} loaded · max ${catalog.maxActiveSkills} active`}
            />
            <ReadinessChip
              label="MCP stack"
              ready={catalog.mcpReady}
              detail={catalog.mcpReady ? `${catalog.mcpTools.length} tool(s)` : "not ready"}
            />
          </>
        )}
      </div>

      {/* 1-click launcher */}
      <div className="mt-3 flex flex-col gap-2 lg:flex-row lg:items-end">
        <div className="min-w-0 flex-1">
          <label htmlFor="redesign-target-slice" className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
            Target slice
          </label>
          <input
            id="redesign-target-slice"
            type="text"
            value={targetSlice}
            onChange={(event) => setTargetSlice(event.target.value)}
            placeholder="components/overview"
            className="h-9 w-full rounded-lg border border-white/10 bg-black/30 px-2.5 font-mono text-xs text-ink-primary placeholder:text-ink-muted focus:border-emerald-400/60 focus:outline-none"
          />
        </div>
        <div className="min-w-0 flex-1">
          <label htmlFor="redesign-goal" className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
            Redesign goal (optional)
          </label>
          <input
            id="redesign-goal"
            type="text"
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            placeholder="Short goal for this redesign slice"
            className="h-9 w-full rounded-lg border border-white/10 bg-black/30 px-2.5 text-xs text-ink-primary placeholder:text-ink-muted focus:border-emerald-400/60 focus:outline-none"
          />
        </div>
        <button
          type="button"
          disabled={busy !== null || !targetSlice.trim()}
          onClick={() => void handleLaunch()}
          className="inline-flex h-9 shrink-0 items-center justify-center gap-2 rounded-lg bg-emerald-400/90 px-3.5 font-mono text-xs font-semibold text-black transition-colors hover:bg-emerald-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Rocket className="h-3.5 w-3.5" aria-hidden="true" />
          {busy === "launch" ? "Starting…" : "Redesign Frontend (1-Click)"}
        </button>
      </div>

      {notice && (
        <p
          role="status"
          className={cn(
            "mt-2 rounded-lg border px-2.5 py-1.5 text-xs",
            notice.tone === "success"
              ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-100"
              : "border-red-400/25 bg-red-400/10 text-red-100"
          )}
        >
          {notice.text}
        </p>
      )}

      {/* Live 8-stage timeline */}
      {run && (
        <div className="mt-3 rounded-lg border border-white/[0.07] bg-black/20 p-2.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-medium text-ink-primary">
              Run {run.runId || "—"} · {run.status}
            </h3>
            <span className="font-mono text-[10px] text-ink-muted">
              Stage {Math.min(reachedStage + (runIsLive ? 1 : 0), 8)} of 8
            </span>
          </div>
          <ol className="grid gap-1 sm:grid-cols-2 xl:grid-cols-4" aria-label="Redesign stages">
            {timeline.map((stage) => (
              <li
                key={stage.type}
                className={cn(
                  "flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px]",
                  stage.status === "complete"
                    ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-100"
                    : stage.status === "active"
                      ? "border-cyan-400/30 bg-cyan-400/10 text-cyan-100"
                      : "border-white/[0.07] text-ink-muted"
                )}
              >
                {stage.status === "complete" ? (
                  <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                ) : (
                  <Clock className="h-3 w-3 shrink-0" aria-hidden="true" />
                )}
                <span className="truncate">{stage.label}</span>
              </li>
            ))}
          </ol>
          {run.events.length > 0 && (
            <ul className="mt-2 space-y-0.5 font-mono text-[10px] text-ink-muted" aria-label="Recent stage events">
              {run.events.slice(-6).map((event, index) => (
                <li key={`${event.type}-${index}`} className="truncate">
                  <span className="text-ink-primary">{event.type}</span>
                  {event.message ? ` — ${event.message}` : ""}
                  {event.timestamp ? ` · ${event.timestamp}` : ""}
                </li>
              ))}
            </ul>
          )}
          {run.error && <p className="mt-2 text-xs text-red-200">{run.error}</p>}
        </div>
      )}

      {/* Level-2 HITL review card */}
      {run && pendingApproval && (
        <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/[0.06] p-3" aria-labelledby="redesign-hitl-title">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="redesign-hitl-title" className="inline-flex items-center gap-1.5 text-xs font-semibold text-amber-100">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              Level-2 HITL Review — Owner Approval Required
            </h3>
            <span
              className={cn(
                "rounded-full border px-1.5 py-0.5 font-mono text-[9px]",
                run.wcagViolations === 0
                  ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-200"
                  : "border-amber-400/30 bg-amber-400/10 text-amber-200"
              )}
            >
              WCAG 2.2 AA: {run.wcagViolations === null ? "unknown" : `${run.wcagViolations} violation(s)`}
            </span>
          </div>

          <dl className="mt-2 grid gap-1.5 font-mono text-[11px] sm:grid-cols-2">
            <div className="flex items-center gap-1.5">
              <GitBranch className="h-3 w-3 text-ink-muted" aria-hidden="true" />
              <dt className="text-ink-muted">Branch</dt>
              <dd className="truncate text-ink-primary">{run.branch ?? "—"}</dd>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-ink-muted">diff_hash</span>
              <dd className="truncate text-ink-primary" title={run.diffHash ?? undefined}>
                {run.diffHash ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="inline text-ink-muted">Props contract: </dt>
              <dd className="inline text-ink-primary">
                {run.propsContractLocked === null
                  ? "Unknown"
                  : run.propsContractLocked
                    ? "Locked"
                    : "Not locked"}
              </dd>
            </div>
            <div>
              <dt className="inline text-ink-muted">Iterations: </dt>
              <dd className="inline text-ink-primary">
                {run.iterationsUsed ?? "—"} / {run.iterationsMax} (max 3)
              </dd>
            </div>
          </dl>

          {run.preview && (
            <div className="mt-2 grid gap-2 sm:grid-cols-2" aria-label="Before and after preview summary">
              <div className="rounded-md border border-white/[0.07] bg-black/25 p-2">
                <p className="mb-1 font-mono text-[9px] uppercase tracking-wider text-ink-muted">Before</p>
                <p className="text-[11px] leading-4 text-ink-primary">{run.preview.before ?? "—"}</p>
              </div>
              <div className="rounded-md border border-white/[0.07] bg-black/25 p-2">
                <p className="mb-1 font-mono text-[9px] uppercase tracking-wider text-ink-muted">After</p>
                <p className="text-[11px] leading-4 text-ink-primary">{run.preview.after ?? "—"}</p>
              </div>
              {run.preview.summary && (
                <p className="text-[11px] leading-4 text-ink-muted sm:col-span-2">{run.preview.summary}</p>
              )}
            </div>
          )}

          {run.toolParams !== null && run.toolParams !== undefined && (
            <details className="mt-2">
              <summary className="cursor-pointer font-mono text-[11px] text-cyan-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300">
                Raw tool parameters (JSON)
              </summary>
              <pre className="mt-1 max-h-48 overflow-auto rounded-md border border-white/[0.07] bg-black/40 p-2 font-mono text-[10px] leading-4 text-ink-primary">
                {JSON.stringify(run.toolParams, null, 2)}
              </pre>
            </details>
          )}

          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleApprove()}
              className="inline-flex h-9 items-center gap-2 rounded-lg bg-emerald-400/90 px-3.5 font-mono text-xs font-semibold text-black transition-colors hover:bg-emerald-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "approve" ? "Approving…" : "Approve Package"}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleRollback()}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-red-400/40 bg-red-400/10 px-3.5 font-mono text-xs font-semibold text-red-100 transition-colors hover:bg-red-400/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "rollback" ? "Rolling back…" : "Atomic Rollback"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
