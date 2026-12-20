"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Image from "next/image";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  GitBranch,
  Palette,
  Play,
  Rocket,
  ShieldCheck,
  Sparkles,
  Square,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { cn } from "@/lib/ui/cn";
import {
  applyRedesignRun,
  approveRedesignRun,
  buildRedesignTimeline,
  fetchRedesignCatalog,
  fetchRedesignRuns,
  isPendingOwnerApproval,
  isTerminalRedesignStatus,
  rollbackRedesignRun,
  startRedesignPreview,
  startRedesignRun,
  stopRedesignPreview,
  type ModelProfile,
  type NormalizedRedesignCatalog,
  type NormalizedRedesignRun,
} from "@/lib/redesign/client";

export interface FrontendRedesignStudioProps {
  defaultTargetSlice?: string;
  pollIntervalMs?: number;
}

const PERSIAN_CHAR = /[\u0600-\u06FF]/;

function dirForFailureReason(reason: string | null): "ltr" | "auto" {
  if (!reason) return "ltr";
  return PERSIAN_CHAR.test(reason) ? "auto" : "ltr";
}

function safePreviewLinkUrl(value: string | null): string {
  return value && /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/.*)?$/.test(value)
    ? value
    : "http://localhost:3001";
}

const PERSIAN_STAGE_LABELS: Record<string, string> = {
  RUN_STARTED: "شروع اجرا",
  STEP_STARTED: "شروع مرحله",
  TOOL_CALL_START: "شروع فراخوانی ابزار",
  TOOL_CALL_RESULT: "نتیجهٔ ابزار",
  STATE_DELTA: "به‌روزرسانی وضعیت",
  PREVIEW_READY: "پیش‌نمایش آماده است",
  HITL_REVIEW_READY: "آمادهٔ بازبینی",
  RUN_COMPLETED: "پایان اجرا",
};

function safePreviewImageUrl(value: string | null): string | null {
  if (!value || /[\u0000-\u0020\\]/.test(value)) return null;
  if (/^data:image\/(?:png|jpe?g|gif|webp|avif);base64,[A-Za-z0-9+/]+={0,2}$/i.test(value)) {
    return value;
  }
  if (value.startsWith("/api/") && !value.startsWith("//")) return value;
  return null;
}

function ReadinessChip({
  label,
  ready,
  detail,
  title,
}: {
  label: React.ReactNode;
  ready: boolean | null;
  detail: string;
  title?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px]",
        ready
          ? "border-emerald-400/25 bg-emerald-400/10 text-primary"
          : "border-amber-400/25 bg-amber-400/10 text-accent-warning"
      )}
      title={title ?? detail}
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
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const copy = isFa
    ? {
        title: "استودیوی بازطراحی فرانت‌اند",
        subtitle: "آذرک · اجرای ایزوله با تأیید مالک",
        dryBadge: "پیش‌نمایش امن",
        liveBadge: "ویرایش واقعی",
        loadingReadiness: "در حال بارگذاری آمادگی…",
        catalogUnavailable: "فهرست آمادگی در دسترس نیست (وضعیت محدود)",
        present: "موجود",
        missing: "ناموجود",
        phaseSkills: "مهارت‌های فازی",
        phaseSkillDetail: (count: number, max: number) => `${count} بارگذاری‌شده · حداکثر ${max} فعال`,
        mcpStack: "پشته",
        mcpUnavailable: "آماده نیست",
        mcpToolCount: (count: number) => `${count} ابزار`,
        readiness: "آمادگی بازطراحی",
        executionMode: "حالت اجرا",
        dryMode: "پیش‌نمایش امن",
        liveMode: "ویرایش واقعی",
        liveHint: "ویرایش فقط در محیط ایزوله انجام می‌شود؛ شاخهٔ اصلی هرگز تغییر نمی‌کند.",
        targetSlice: "برش هدف",
        goal: "هدف بازطراحی (اختیاری)",
        goalPlaceholder: "هدف کوتاه این برش را بنویسید",
        launch: "بازطراحی فرانت‌اند (یک‌کلیک)",
        starting: "در حال شروع…",
        started: (target: string) => `اجرای بازطراحی برای ${target} آغاز شد.`,
        launchFailed: "شروع اجرای بازطراحی ناموفق بود.",
        approved: "بستهٔ بازطراحی تأیید شد.",
        approveFailed: "تأیید ناموفق بود.",
        rolledBack: "بازگشت به وضعیت پاک با موفقیت انجام شد.",
        rollbackFailed: "بازگشت ناموفق بود.",
        run: "اجرا",
        stage: (number: number) => `مرحلهٔ ${number} از ۸`,
        stages: "مراحل بازطراحی",
        recentEvents: "رویدادهای اخیر مراحل",
        reviewTitle: "بازبینی انسانی سطح ۲ — نیازمند تأیید مالک",
        liveEdit: "ویرایش واقعی",
        dryRun: "پیش‌نمایش امن",
        locked: "قفل‌شده",
        broken: "شکسته",
        unknown: "نامشخص",
        wcagViolations: (count: number | null) =>
          count === null ? "تعداد تخلف نامشخص" : `${count} تخلف`,
        branch: "شاخه",
        iterations: "تکرارها",
        maxIterations: "(حداکثر ۳)",
        changedFiles: "فایل‌های تغییرکرده",
        unifiedDiff: "تفاوت یکپارچهٔ کد",
        fileCount: (count: number) => `${count} فایل`,
        noDiff: "تفاوت یکپارچه‌ای ارائه نشده است.",
        changedFilesLabel: "فایل‌های تغییرکرده",
        visualPreview: "پیش‌نمایش تصویری قبل / بعد",
        before: "قبل",
        after: "بعد",
        beforeFrame: "پیش‌نمایش قبل از بازطراحی",
        afterFrame: "پیش‌نمایش بعد از بازطراحی",
        notCaptured: "ثبت نشده",
        staticDiff: "فقط تفاوت ایستا — برای تصویر زنده، ثبت با Playwright را فعال کنید",
        captureMode: "حالت ثبت:",
        noScreenshot: "تصویر زنده‌ای ثبت نشده است.",
        beforeArtifact: "شناسهٔ اثر قبل",
        afterArtifact: "شناسهٔ اثر بعد",
        rawParams: "پارامترهای خام ابزار",
        approve: "تأیید بسته",
        approving: "در حال تأیید…",
        rollback: "بازگشت اتمیک (Rollback)",
        rollingBack: "در حال بازگشت…",
        actionsTitle: "کنترل‌های پیش‌نمایش و اعمال",
        profileLabel: "پروفایل مدل",
        profileAuto: "خودکار (Gateway)",
        profileFast: "سریع محلی (Ollama 4B)",
        profileDeep: "عمیق محلی (AirLLM)",
        startPreview: "پیش‌نمایش زنده (:3001)",
        stopPreview: "توقف پیش‌نمایش",
        stoppingPreview: "در حال توقف پیش‌نمایش…",
        previewOpen: "باز کردن پیش‌نمایش (:3001)",
        mainDashboard: "داشبورد اصلی (:3000)",
        previewStarted: "پیش‌نمایش زنده (:3001) شروع شد.",
        previewStopped: "پیش‌نمایش متوقف شد.",
        previewFailed: "شروع/توقف پیش‌نمایش ناموفق بود.",
        apply: "اعمال روی داشبورد اصلی (:3000)",
        applyStarted: "در حال اعمال روی داشبورد اصلی (:3000)…",
        applyArmed: "کلیک دوباره برای تأیید نهایی…",
        applyConfirm: "تأیید نهایی: ادغام در main و بازسازی/ریاستارت انجام می‌شود. ادامه می‌دهید؟",
        applyFailed: "اعمال ناموفق بود.",
        applied: "اعمال روی داشبورد اصلی (:3000) با موفقیت انجام شد.",
        appliedBanner: "اعمال شد روی داشبورد اصلی (:3000)",
        blockedDiagnostic: "این اجرا مسدود شد. دلیل دقیق:",
        blockedCleanUp: "پاک‌سازی Worktree (Rollback)",
        json: "JSON",
      }
    : {
        title: "Frontend Redesign Studio",
        subtitle: "1-click · isolated execution · owner approval",
        dryBadge: "dry-run · blueprint",
        liveBadge: "live edit",
        loadingReadiness: "Loading readiness…",
        catalogUnavailable: "Catalog unavailable (degraded)",
        present: "present",
        missing: "missing",
        phaseSkills: "Phase skills",
        phaseSkillDetail: (count: number, max: number) => `${count} loaded · max ${max} active`,
        mcpStack: "MCP stack",
        mcpUnavailable: "not ready",
        mcpToolCount: (count: number) => `${count} tool(s)`,
        readiness: "Redesign readiness",
        executionMode: "Execution mode",
        dryMode: "Dry-Run (Blueprint)",
        liveMode: "Live Edit (Artemis-4B)",
        liveHint: "Edits run only in an isolated Git worktree; main is never modified.",
        targetSlice: "Target slice",
        goal: "Redesign goal (optional)",
        goalPlaceholder: "Short goal for this redesign slice",
        launch: "Redesign Frontend (1-Click)",
        starting: "Starting…",
        started: (target: string) => `Redesign run started for ${target}.`,
        launchFailed: "Failed to start redesign run.",
        approved: "Redesign package approved.",
        approveFailed: "Approval failed.",
        rolledBack: "Rollback completed to a clean state.",
        rollbackFailed: "Rollback failed.",
        run: "Run",
        stage: (number: number) => `Stage ${number} of 8`,
        stages: "Redesign stages",
        recentEvents: "Recent stage events",
        reviewTitle: "Level-2 HITL Review — Owner Approval Required",
        liveEdit: "Live Edit",
        dryRun: "Dry-Run",
        locked: "Locked",
        broken: "Broken",
        unknown: "Unknown",
        wcagViolations: (count: number | null) =>
          count === null ? "unknown violations" : `${count} violation(s)`,
        branch: "Branch",
        iterations: "Iterations",
        maxIterations: "(max 3)",
        changedFiles: "Changed files",
        unifiedDiff: "Unified Diff",
        fileCount: (count: number) => `${count} file(s)`,
        noDiff: "No unified diff was supplied.",
        changedFilesLabel: "Changed files",
        visualPreview: "Before / After Visual Preview",
        before: "Before",
        after: "After",
        beforeFrame: "Before redesign preview",
        afterFrame: "After redesign preview",
        notCaptured: "Not captured",
        staticDiff: "Static diff only — enable Playwright capture for live screenshots",
        captureMode: "Capture mode:",
        noScreenshot: "No live screenshot captured.",
        beforeArtifact: "Before artifact",
        afterArtifact: "After artifact",
        rawParams: "Raw tool parameters",
        approve: "Approve Package",
        approving: "Approving…",
        rollback: "Atomic Rollback",
        rollingBack: "Rolling back…",
        actionsTitle: "Preview & apply controls",
        profileLabel: "Model profile",
        profileAuto: "Auto (Gateway)",
        profileFast: "Fast Local (Ollama 4B)",
        profileDeep: "Deep Local (AirLLM)",
        startPreview: "Start Live Preview (:3001)",
        stopPreview: "Stop Preview",
        stoppingPreview: "Stopping preview…",
        previewOpen: "Open preview (:3001)",
        mainDashboard: "Main dashboard (:3000)",
        previewStarted: "Live preview (:3001) started.",
        previewStopped: "Live preview stopped.",
        previewFailed: "Start/stop preview failed.",
        apply: "Apply to Main Dashboard (:3000)",
        applyStarted: "Applying to main dashboard (:3000)…",
        applyArmed: "Click again to confirm apply…",
        applyConfirm: "Final confirm: this merges into main and rebuilds/restarts. Continue?",
        applyFailed: "Apply failed.",
        applied: "Applied to main dashboard (:3000).",
        appliedBanner: "Applied to main dashboard (:3000)",
        blockedDiagnostic: "This run is blocked. Exact reason:",
        blockedCleanUp: "Clean Up Worktree (Rollback)",
        json: "JSON",
      };
  const [catalog, setCatalog] = useState<NormalizedRedesignCatalog | null>(null);
  const [targetSlice, setTargetSlice] = useState(defaultTargetSlice);
  const [goal, setGoal] = useState("");
  const [dryRun, setDryRun] = useState(true);
  const [modelProfile, setModelProfile] = useState<ModelProfile>("auto");
  const [run, setRun] = useState<NormalizedRedesignRun | null>(null);
  const [busy, setBusy] = useState<
    | "launch"
    | "approve"
    | "rollback"
    | "preview-start"
    | "preview-stop"
    | "apply"
    | null
  >(null);
  const [applyArmed, setApplyArmed] = useState(false);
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
        text: err instanceof Error ? err.message : copy.catalogUnavailable,
      });
    }
  }, [copy.catalogUnavailable]);

  const loadLatestRun = useCallback(async () => {
    try {
      const runs = await fetchRedesignRuns();
      const currentId = runIdRef.current;
      const next =
        runs.find((candidate) => candidate.runId === currentId) ??
        runs.find((candidate) => !isTerminalRedesignStatus(candidate.status)) ??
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
    // Defer initial async loads to avoid synchronous setState inside the effect body.
    const timer = window.setTimeout(() => {
      void loadCatalog();
      void loadLatestRun();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [loadCatalog, loadLatestRun]);

  const runIsLive = Boolean(run && !isTerminalRedesignStatus(run.status));
  const runIsPolling = Boolean(
    run && !isTerminalRedesignStatus(run.status) && !isPendingOwnerApproval(run)
  );
  useEffect(() => {
    if (!runIsPolling) return;
    const timer = setInterval(() => void loadLatestRun(), Math.max(1000, pollIntervalMs));
    return () => clearInterval(timer);
  }, [loadLatestRun, pollIntervalMs, runIsPolling]);

  // Reset the two-step apply confirmation whenever the active run or its status changes.
  const runArmKey = `${run?.runId ?? ""}:${run?.status ?? ""}`;
  const [prevRunArmKey, setPrevRunArmKey] = useState(runArmKey);
  if (runArmKey !== prevRunArmKey) {
    setPrevRunArmKey(runArmKey);
    setApplyArmed(false);
  }

  const handleLaunch = async () => {
    const target = targetSlice.trim();
    if (!target || busy) return;
    setBusy("launch");
    setNotice(null);
    try {
      const next = await startRedesignRun({
        targetSlice: target,
        goal: goal.trim() || undefined,
        dryRun,
        modelProfile,
      });
      runIdRef.current = next.runId;
      setRun(next);
      setNotice({ tone: "success", text: copy.started(target) });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.launchFailed,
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
      setNotice({ tone: "success", text: copy.approved });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.approveFailed,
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
      setNotice({ tone: "success", text: copy.rolledBack });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.rollbackFailed,
      });
    } finally {
      setBusy(null);
    }
  };

  const handleStartPreview = async () => {
    if (!run?.runId || busy) return;
    setBusy("preview-start");
    setNotice(null);
    try {
      const next = await startRedesignPreview(run.runId);
      runIdRef.current = next.runId || run.runId;
      setRun(next);
      setNotice({ tone: "success", text: copy.previewStarted });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.previewFailed,
      });
    } finally {
      setBusy(null);
    }
  };

  const handleStopPreview = async () => {
    if (!run?.runId || busy) return;
    setBusy("preview-stop");
    setNotice(null);
    try {
      const next = await stopRedesignPreview(run.runId);
      runIdRef.current = next.runId || run.runId;
      setRun(next);
      setNotice({ tone: "success", text: copy.previewStopped });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.previewFailed,
      });
    } finally {
      setBusy(null);
    }
  };

  const handleApply = async () => {
    if (!run?.runId || busy) return;
    if (!applyArmed) {
      setApplyArmed(true);
      return;
    }
    setApplyArmed(false);
    setBusy("apply");
    setNotice(null);
    try {
      const next = await applyRedesignRun(run.runId);
      runIdRef.current = next.runId || run.runId;
      setRun(next);
      setNotice({ tone: "success", text: copy.applied });
    } catch (err) {
      setNotice({
        tone: "error",
        text: err instanceof Error ? err.message : copy.applyFailed,
      });
    } finally {
      setBusy(null);
    }
  };

  const timeline = run ? buildRedesignTimeline(run.events) : [];
  const reachedStage = timeline.filter((stage) => stage.status === "complete").length;
  const pendingApproval = isPendingOwnerApproval(run);
  const isBlocked = Boolean(run && (run.status === "BLOCKED" || run.failureReason));
  const isApplied = Boolean(run && (run.status === "APPLIED" || run.applyResult?.applied));
  const showPreviewControls = Boolean(
    run && (isPendingOwnerApproval(run) || run.status === "APPROVED_READY_FOR_MERGE")
  );
  const showApplyControls = Boolean(
    run && (run.status === "APPROVED_READY_FOR_MERGE" || run.status === "APPROVED")
  );
  const previewActive = Boolean(run?.previewServer.active);
  const previewUrl = safePreviewLinkUrl(run?.previewServer.url ?? null);
  const mergeCommitShort = run?.applyResult?.mergeCommit
    ? run.applyResult.mergeCommit.slice(0, 8)
    : null;
  const preview = run?.preview ?? null;
  const beforeImage = safePreviewImageUrl(preview?.beforeImageUrl ?? null);
  const afterImage = safePreviewImageUrl(preview?.afterImageUrl ?? null);
  const beforeArtifact = preview?.beforeArtifactId ?? preview?.before ?? copy.notCaptured;
  const afterArtifact = preview?.afterArtifactId ?? preview?.after ?? copy.notCaptured;

  return (
    <section
      aria-labelledby="redesign-studio-title"
      aria-live="polite"
      dir={isFa ? "rtl" : "ltr"}
      className="rounded-xl border border-border-subtle bg-surface p-3 text-ink-primary"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Palette className="h-4 w-4 text-emerald-300" aria-hidden="true" />
          <h2 id="redesign-studio-title" className="text-sm font-semibold">
            {copy.title}
          </h2>
          <span className="rounded-full border border-cyan-400/25 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[9px] text-primary">
            {dryRun ? (
              isFa ? (
                <>{copy.dryBadge} (<bdi dir="ltr">Dry-Run</bdi>)</>
              ) : (
                copy.dryBadge
              )
            ) : (
              <>
                {copy.liveBadge} · <bdi dir="ltr" className="font-mono">worktree</bdi>{" "}
                {isFa ? "ایزوله" : "isolated"}
              </>
            )}
          </span>
        </div>
        <span className="inline-flex items-center gap-1 text-[10px] text-ink-muted">
          <Sparkles className="h-3 w-3" aria-hidden="true" />
          {copy.subtitle}
        </span>
      </div>

      {/* Readiness strip */}
      <div className="mt-3 flex flex-wrap items-center gap-1.5" aria-label={copy.readiness}>
        {!catalog ? (
          <span role="status" className="font-mono text-[10px] text-ink-muted">
            {copy.loadingReadiness}
          </span>
        ) : catalog.hasError ? (
          <span className="inline-flex items-center gap-1 font-mono text-[10px] text-amber-300">
            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
            {copy.catalogUnavailable}
          </span>
        ) : (
          <>
            <ReadinessChip
              label={<bdi dir="ltr" className="font-mono">DESIGN.md</bdi>}
              ready={catalog.designMdPresent}
              detail={catalog.designMdPresent ? copy.present : copy.missing}
            />
            <ReadinessChip
              label={<bdi dir="ltr" className="font-mono">AGENTS.md</bdi>}
              ready={catalog.agentsMdPresent}
              detail={catalog.agentsMdPresent ? copy.present : copy.missing}
            />
            <ReadinessChip
              label={copy.phaseSkills}
              ready={catalog.skills.length > 0}
              detail={copy.phaseSkillDetail(catalog.skills.length, catalog.maxActiveSkills)}
            />
            <ReadinessChip
              label={isFa ? <>پشته <bdi dir="ltr" className="font-mono">MCP</bdi></> : copy.mcpStack}
              ready={catalog.mcpReady}
              detail={catalog.mcpReady ? copy.mcpToolCount(catalog.mcpTools.length) : copy.mcpUnavailable}
            />
          </>
        )}
      </div>

      {/* 1-click launcher */}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <span className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
          {copy.executionMode}
        </span>
        <div
          role="group"
          aria-label={copy.executionMode}
          className="inline-flex rounded-full border border-border-subtle bg-canvas p-0.5"
        >
          <button
            type="button"
            aria-pressed={dryRun}
            onClick={() => setDryRun(true)}
            className={cn(
              "rounded-full px-3 py-1 font-mono text-[10px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300",
              dryRun ? "bg-primary text-primary-foreground" : "text-ink-muted hover:text-ink-primary"
            )}
          >
            {isFa ? (
              <>{copy.dryMode} (<bdi dir="ltr">Dry-Run</bdi>)</>
            ) : (
              copy.dryMode
            )}
          </button>
          <button
            type="button"
            aria-pressed={!dryRun}
            onClick={() => setDryRun(false)}
            className={cn(
              "rounded-full px-3 py-1 font-mono text-[10px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300",
              !dryRun ? "bg-primary text-primary-foreground" : "text-ink-muted hover:text-ink-primary"
            )}
          >
            {isFa ? (
              <>{copy.liveMode} (<bdi dir="ltr">Artemis-4B</bdi>)</>
            ) : (
              copy.liveMode
            )}
          </button>
        </div>
        {!dryRun && (
          <p className="text-[11px] text-primary">
            {isFa ? (
              <>
                ویرایش فقط در <bdi dir="ltr" className="font-mono">Git worktree</bdi> ایزوله انجام می‌شود؛
                شاخهٔ <bdi dir="ltr" className="font-mono">main</bdi> هرگز تغییر نمی‌کند.
              </>
            ) : (
              copy.liveHint
            )}
          </p>
        )}
        {!dryRun && (
          <div className="inline-flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
              {copy.profileLabel}
            </span>
            <div
              role="group"
              aria-label={copy.profileLabel}
              className="inline-flex flex-wrap rounded-full border border-border-subtle bg-canvas p-0.5"
            >
              {(["auto", "fast", "deep"] as const).map((profile) => (
                <button
                  key={profile}
                  type="button"
                  aria-pressed={modelProfile === profile}
                  onClick={() => setModelProfile(profile)}
                  className={cn(
                    "rounded-full px-2.5 py-1 font-mono text-[10px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300",
                    modelProfile === profile
                      ? "bg-primary text-primary-foreground"
                      : "text-ink-muted hover:text-ink-primary"
                  )}
                >
                  {profile === "auto"
                    ? copy.profileAuto
                    : profile === "fast"
                      ? copy.profileFast
                      : copy.profileDeep}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
      <div className="mt-3 flex flex-col gap-2 lg:flex-row lg:items-end">
        <div className="min-w-0 flex-1">
          <label htmlFor="redesign-target-slice" className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
            {isFa ? (
              <>برش هدف (<bdi dir="ltr">Target Slice</bdi>)</>
            ) : (
              copy.targetSlice
            )}
          </label>
          <input
            id="redesign-target-slice"
            type="text"
            dir="ltr"
            value={targetSlice}
            onChange={(event) => setTargetSlice(event.target.value)}
            placeholder="components/overview"
            className="h-9 w-full rounded-lg border border-border-subtle bg-canvas px-2.5 font-mono text-xs text-ink-primary placeholder:text-ink-muted focus:border-emerald-400/60 focus:outline-none"
          />
        </div>
        <div className="min-w-0 flex-1">
          <label htmlFor="redesign-goal" className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
            {copy.goal}
          </label>
          <input
            id="redesign-goal"
            type="text"
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            placeholder={copy.goalPlaceholder}
            className="h-9 w-full rounded-lg border border-border-subtle bg-canvas px-2.5 text-xs text-ink-primary placeholder:text-ink-muted focus:border-emerald-400/60 focus:outline-none"
          />
        </div>
        <button
          type="button"
          disabled={busy !== null || !targetSlice.trim()}
          onClick={() => void handleLaunch()}
          className="inline-flex h-9 shrink-0 items-center justify-center gap-2 rounded-lg bg-primary px-3.5 font-mono text-xs font-semibold text-primary-foreground transition-colors hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Rocket className="h-3.5 w-3.5" aria-hidden="true" />
          {busy === "launch" ? copy.starting : copy.launch}
        </button>
      </div>

      {notice && (
        <p
          role="status"
          className={cn(
            "mt-2 rounded-lg border px-2.5 py-1.5 text-xs",
            notice.tone === "success"
              ? "border-emerald-400/25 bg-emerald-400/10 text-primary"
              : "border-red-400/25 bg-red-400/10 text-accent-danger"
          )}
        >
          {notice.text}
        </p>
      )}

      {/* Live 8-stage timeline */}
      {run && (
        <div className="mt-3 rounded-lg border border-border-subtle bg-canvas p-2.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-medium text-ink-primary">
              {copy.run}{" "}
              <bdi dir="ltr" className="font-mono">
                {run.runId || "—"} · {run.status}
              </bdi>
            </h3>
            <span className="font-mono text-[10px] text-ink-muted">
              {copy.stage(Math.min(reachedStage + (runIsLive ? 1 : 0), 8))}
            </span>
          </div>
          <ol className="grid gap-1 sm:grid-cols-2 xl:grid-cols-4" aria-label={copy.stages}>
            {timeline.map((stage) => (
              <li
                key={stage.type}
                className={cn(
                  "flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px]",
                  stage.status === "complete"
                    ? "border-emerald-400/25 bg-emerald-400/10 text-primary"
                    : stage.status === "active"
                      ? "border-cyan-400/30 bg-cyan-400/10 text-primary"
                      : "border-border-subtle text-ink-muted"
                )}
              >
                {stage.status === "complete" ? (
                  <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                ) : (
                  <Clock className="h-3 w-3 shrink-0" aria-hidden="true" />
                )}
                <span className="truncate">
                  {isFa ? PERSIAN_STAGE_LABELS[stage.type] ?? "رویداد" : stage.label}
                </span>
              </li>
            ))}
          </ol>
          {run.events.length > 0 && (
            <ul className="mt-2 space-y-0.5 font-mono text-[10px] text-ink-muted" aria-label={copy.recentEvents}>
              {run.events.slice(-6).map((event, index) => (
                <li key={`${event.type}-${index}`} className="truncate">
                  <bdi dir="ltr" className="text-ink-primary">{event.type}</bdi>
                  {event.message ? <span dir="auto"> — {event.message}</span> : ""}
                  {event.timestamp ? <bdi dir="ltr"> · {event.timestamp}</bdi> : ""}
                </li>
              ))}
            </ul>
          )}
          {run.error && <p dir="auto" className="mt-2 text-xs text-accent-danger">{run.error}</p>}
        </div>
      )}

      {/* Level-2 HITL review card */}
      {run && pendingApproval && (
        <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/[0.06] p-3" aria-labelledby="redesign-hitl-title">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="redesign-hitl-title" className="inline-flex items-center gap-1.5 text-xs font-semibold text-accent-warning">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.reviewTitle}
            </h3>
            <div className="flex flex-wrap gap-1.5">
              <span
                className={cn(
                  "rounded-full border px-1.5 py-0.5 font-mono text-[9px]",
                  run.mode === "live_edit"
                    ? "border-emerald-400/30 bg-emerald-400/10 text-primary"
                    : "border-cyan-400/30 bg-cyan-400/10 text-primary"
                )}
              >
                {run.mode === "live_edit" ? (
                  <>
                    {copy.liveEdit}
                    {run.modelUsed && (
                      <bdi dir="ltr" className="ml-1 font-mono">· {run.modelUsed}</bdi>
                    )}
                  </>
                ) : (
                  copy.dryRun
                )}
              </span>
              <span
                className={cn(
                  "rounded-full border px-1.5 py-0.5 font-mono text-[9px]",
                  run.propsContractLocked === true
                    ? "border-emerald-400/30 bg-emerald-400/10 text-primary"
                    : run.propsContractLocked === false
                      ? "border-red-400/30 bg-red-400/10 text-accent-danger"
                      : "border-amber-400/30 bg-amber-400/10 text-accent-warning"
                )}
              >
                {isFa ? "قرارداد " : ""}
                <bdi dir="ltr" className="font-mono">{isFa ? "Props" : "Props contract"}</bdi>
                {isFa ? ": " : ": "}
                {run.propsContractLocked === null
                  ? copy.unknown
                  : run.propsContractLocked
                    ? copy.locked
                    : copy.broken}
              </span>
              <span
                className={cn(
                  "rounded-full border px-1.5 py-0.5 font-mono text-[9px]",
                  run.wcagViolations === 0
                    ? "border-emerald-400/30 bg-emerald-400/10 text-primary"
                    : "border-amber-400/30 bg-amber-400/10 text-accent-warning"
                )}
              >
                <bdi dir="ltr" className="font-mono">WCAG 2.2 AA</bdi>:{" "}
                {copy.wcagViolations(run.wcagViolations)}
              </span>
            </div>
          </div>

          <dl className="mt-2 grid gap-1.5 font-mono text-[11px] sm:grid-cols-2">
            <div className="flex items-center gap-1.5">
              <GitBranch className="h-3 w-3 text-ink-muted" aria-hidden="true" />
              <dt className="text-ink-muted">{copy.branch}</dt>
              <dd dir="ltr" className="truncate font-mono text-ink-primary">{run.branch ?? "—"}</dd>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-ink-muted">
                {isFa ? "هش " : ""}
                <bdi dir="ltr" className="font-mono">diff_hash</bdi>
              </span>
              <dd dir="ltr" className="truncate font-mono text-ink-primary" title={run.diffHash ?? undefined}>
                {run.diffHash ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="inline text-ink-muted">{copy.iterations}: </dt>
              <dd className="inline text-ink-primary">
                <bdi dir="ltr" className="font-mono">
                  {run.iterationsUsed ?? "—"} / {run.iterationsMax}
                </bdi>
                {" "}{copy.maxIterations}
              </dd>
            </div>
            <div>
              <dt className="inline text-ink-muted">{copy.changedFiles}: </dt>
              <dd dir="ltr" className="inline font-mono text-ink-primary">
                {run.changedFiles.length} · +{run.diffStats?.insertions ?? "—"} / -{run.diffStats?.deletions ?? "—"}
              </dd>
            </div>
          </dl>

          <details className="mt-2 rounded-md border border-border-subtle bg-canvas">
            <summary className="cursor-pointer px-2.5 py-2 font-mono text-[11px] text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300">
              {isFa ? (
                <>تفاوت یکپارچهٔ <bdi dir="ltr">Diff</bdi></>
              ) : (
                copy.unifiedDiff
              )}
              {run.diffStats && (
                <bdi dir="ltr" className="ml-2 text-ink-muted">
                  {copy.fileCount(run.diffStats.files)} · +{run.diffStats.insertions} / -{run.diffStats.deletions}
                </bdi>
              )}
            </summary>
            {run.changedFiles.length > 0 && (
              <ul className="flex flex-wrap gap-1.5 px-2.5 pb-2" aria-label={copy.changedFilesLabel} dir="ltr">
                {run.changedFiles.map((file) => (
                  <li
                    key={file}
                    className="max-w-full truncate rounded border border-border-subtle bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-ink-muted"
                  >
                    {file}
                  </li>
                ))}
              </ul>
            )}
            {run.diffPreview ? (
              <pre
                dir="ltr"
                className="max-h-80 overflow-auto border-t border-border-subtle p-2.5 font-mono text-[10px] leading-5 text-ink-primary"
                aria-label={isFa ? "تفاوت یکپارچهٔ کد" : "Unified code diff"}
              >
                {run.diffPreview.split("\n").map((line, index) => {
                  const isHeader = line.startsWith("+++") || line.startsWith("---");
                  const lineClass = isHeader
                    ? "text-ink-muted"
                    : line.startsWith("+")
                      ? "bg-emerald-400/[0.08] text-primary"
                      : line.startsWith("-")
                        ? "bg-rose-400/[0.08] text-accent-danger"
                        : "text-ink-primary";
                  return (
                    <span key={index} className={cn("block min-w-max", lineClass)}>
                      {line || " "}
                    </span>
                  );
                })}
              </pre>
            ) : (
              <p className="px-2.5 pb-2.5 text-[11px] text-ink-muted">{copy.noDiff}</p>
            )}
          </details>

          {preview && (
            <section className="mt-2" aria-label={copy.visualPreview}>
              <h4 className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {copy.visualPreview}
              </h4>
              {beforeImage || afterImage ? (
                <div className="grid gap-2 sm:grid-cols-2">
                  {[
                    {
                      label: copy.before,
                      alt: copy.beforeFrame,
                      src: beforeImage,
                      artifact: beforeArtifact,
                    },
                    {
                      label: copy.after,
                      alt: copy.afterFrame,
                      src: afterImage,
                      artifact: afterArtifact,
                    },
                  ].map((frame) => (
                    <div
                      key={frame.label}
                      className="overflow-hidden rounded-md border border-border-subtle bg-canvas"
                    >
                      <p className="px-2 py-1 font-mono text-[9px] uppercase tracking-wider text-ink-muted">
                        {frame.label}
                      </p>
                      {frame.src ? (
                        <Image
                          src={frame.src}
                          alt={frame.alt}
                          width={720}
                          height={405}
                          unoptimized
                          className="aspect-video w-full object-contain"
                        />
                      ) : (
                        <p dir="ltr" className="px-2 pb-2 font-mono text-[10px] text-ink-muted">{frame.artifact}</p>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="rounded-md border border-border-subtle bg-canvas px-2.5 py-2">
                  <p className="text-[11px] text-ink-muted">
                    {preview.captureMode === "static_diff_only"
                      ? copy.staticDiff
                      : preview.captureMode
                        ? <>{copy.captureMode} <bdi dir="ltr" className="font-mono">{preview.captureMode}</bdi></>
                        : copy.noScreenshot}
                  </p>
                  <div className="mt-1 grid gap-1 text-[10px] text-ink-muted sm:grid-cols-2">
                    <p>{copy.beforeArtifact}: <bdi dir="ltr" className="font-mono">{beforeArtifact}</bdi></p>
                    <p>{copy.afterArtifact}: <bdi dir="ltr" className="font-mono">{afterArtifact}</bdi></p>
                  </div>
                </div>
              )}
              {preview.summary && (
                <p dir="auto" className="mt-1.5 text-[11px] leading-4 text-ink-muted">{preview.summary}</p>
              )}
            </section>
          )}

          {run.toolParams !== null && run.toolParams !== undefined && (
            <details className="mt-2">
              <summary className="cursor-pointer font-mono text-[11px] text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300">
                {copy.rawParams}{" "}
                (<bdi dir="ltr">{copy.json}</bdi>)
              </summary>
              <pre dir="ltr" className="mt-1 max-h-48 overflow-auto rounded-md border border-border-subtle bg-canvas p-2 font-mono text-[10px] leading-4 text-ink-primary">
                {JSON.stringify(run.toolParams, null, 2)}
              </pre>
            </details>
          )}

          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleApprove()}
              className="inline-flex h-9 items-center gap-2 rounded-lg bg-primary px-3.5 font-mono text-xs font-semibold text-primary-foreground transition-colors hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "approve" ? copy.approving : copy.approve}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleRollback()}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-red-400/40 bg-red-400/10 px-3.5 font-mono text-xs font-semibold text-accent-danger transition-colors hover:bg-red-400/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "rollback" ? copy.rollingBack : copy.rollback}
            </button>
          </div>
        </div>
      )}

      {isBlocked && run && (
        <div
          className="mt-3 rounded-lg border border-rose-400/40 bg-rose-400/[0.07] p-3"
          role="alert"
          aria-labelledby="redesign-blocked-title"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="redesign-blocked-title" className="inline-flex items-center gap-1.5 text-xs font-semibold text-accent-danger">
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
              {copy.blockedDiagnostic}
            </h3>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleRollback()}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-rose-400/40 bg-rose-400/10 px-3.5 font-mono text-xs font-semibold text-accent-danger transition-colors hover:bg-rose-400/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "rollback" ? copy.rollingBack : copy.blockedCleanUp}
            </button>
          </div>
          {run.failureReason && (
            <pre
              dir={dirForFailureReason(run.failureReason)}
              className="mt-2 max-h-48 overflow-auto rounded-md border border-rose-400/25 bg-canvas p-2 font-mono text-[11px] leading-5 text-accent-danger"
            >
              {run.failureReason}
            </pre>
          )}
        </div>
      )}

      {run && (showPreviewControls || showApplyControls) && (
        <div
          className="mt-3 rounded-lg border border-cyan-400/25 bg-cyan-400/[0.05] p-3"
          aria-labelledby="redesign-actions-title"
        >
          <h3 id="redesign-actions-title" className="inline-flex items-center gap-1.5 text-xs font-semibold text-primary">
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.actionsTitle}
          </h3>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleStartPreview()}
              className="inline-flex h-9 items-center gap-2 rounded-lg bg-primary px-3.5 font-mono text-xs font-semibold text-primary-foreground transition-colors hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              {busy === "preview-start" ? copy.starting : copy.startPreview}
            </button>
            {previewActive && (
              <>
                <a
                  href={previewUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-cyan-400/40 bg-cyan-400/10 px-3.5 font-mono text-xs font-semibold text-primary transition-colors hover:bg-cyan-400/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                >
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                  {copy.previewOpen}
                </a>
                <a
                  href="/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-border-subtle bg-canvas px-3.5 font-mono text-xs font-semibold text-ink-primary transition-colors hover:bg-surface-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                >
                  {copy.mainDashboard}
                </a>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void handleStopPreview()}
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-border-subtle bg-canvas px-3.5 font-mono text-xs font-semibold text-ink-primary transition-colors hover:bg-surface-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Square className="h-3.5 w-3.5" aria-hidden="true" />
                  {busy === "preview-stop" ? copy.stoppingPreview : copy.stopPreview}
                </button>
              </>
            )}
          </div>
          {showApplyControls && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => void handleApply()}
                className={cn(
                  "inline-flex h-9 items-center gap-2 rounded-lg px-3.5 font-mono text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-50",
                  applyArmed
                    ? "bg-accent-warning text-primary-foreground hover:opacity-90 focus-visible:ring-amber-300"
                    : "bg-primary text-primary-foreground hover:opacity-90 focus-visible:ring-emerald-300"
                )}
              >
                <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                {busy === "apply" ? copy.applyStarted : applyArmed ? copy.applyArmed : copy.apply}
              </button>
              {applyArmed && (
                <span className="text-[11px] text-accent-warning">{copy.applyConfirm}</span>
              )}
            </div>
          )}
        </div>
      )}

      {isApplied && run && (
        <div
          className="mt-3 rounded-lg border border-emerald-400/40 bg-emerald-400/[0.08] p-3"
          role="status"
          aria-labelledby="redesign-applied-title"
        >
          <h3 id="redesign-applied-title" className="inline-flex items-center gap-1.5 text-xs font-semibold text-primary">
            <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
            {copy.appliedBanner}
          </h3>
          {run.applyResult?.mergeCommit && (
            <p className="mt-1 font-mono text-[11px] text-primary">
              <bdi dir="ltr">{mergeCommitShort}</bdi>
            </p>
          )}
          <p className="mt-1 text-[11px] text-primary">
            {isFa ? "بازسازی: " : "rebuilt: "}
            {run.applyResult?.rebuilt ? (isFa ? "بله" : "yes") : (isFa ? "خیر" : "no")}{" "}
            {isFa ? "· ریاستارت: " : "· restarted: "}
            {run.applyResult?.restarted ? (isFa ? "بله" : "yes") : (isFa ? "خیر" : "no")}
            {run.applyResult?.detail ? ` — ${run.applyResult.detail}` : ""}
          </p>
        </div>
      )}
    </section>
  );
}
