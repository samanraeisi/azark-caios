"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Database,
  FlaskConical,
  Gauge,
  GraduationCap,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { ActionButton, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import { DataTable } from "@/components/data-table";
import type { DataTableColumn } from "@/components/data-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";
import { ProcessTimeline } from "@/components/process-timeline";
import type { ProcessTimelineStage, ProcessTimelineStatus } from "@/components/process-timeline";
import { SplitButton } from "@/components/split-button";
import { cn } from "@/lib/ui/cn";
import {
  exportDistillationDataset,
  fetchDistillationStatus,
  fetchDistillationTraces,
  getEvaluationHistory,
  getTrainingRunsResponse,
  harvestDistillationBatch,
  promoteStudentModel,
  rollbackStudentModel,
  runStudentEvaluation,
  startStudentTraining,
  type DistillationDomain,
  type DistillationEvalSuite,
  type DistillationEvaluationResult,
  type DistillationStatus,
  type DistillationSuiteScore,
  type DistillationTrace,
  type DistillationTrainingRun,
  type EmployeeRolesCatalog,
} from "@/services/distillationApi";

const DOMAINS: DistillationDomain[] = ["persian_chat", "tool_json", "code_debug"];

const DOMAIN_LABELS: Record<DistillationDomain, { en: string; fa: string }> = {
  persian_chat: { en: "Persian Chat", fa: "گفت‌وگوی فارسی" },
  tool_json: { en: "Tool JSON", fa: "ابزار JSON" },
  code_debug: { en: "Code Debug", fa: "رفع اشکال کد" },
};

const DEFAULT_BASE_MODEL_PATH = "~/AZARK/models/Qwen3-1.7B";
const DEFAULT_OLLAMA_BASE_MODEL = "qwen3:1.7b";
const DEFAULT_BASELINE_MODEL = "azark-4b-artemis-textonly:latest";

const BASE_MODEL_PRESETS = [
  { name: "Qwen3-1.7B", path: DEFAULT_BASE_MODEL_PATH, ollama: DEFAULT_OLLAMA_BASE_MODEL },
  {
    name: "Qwen3-0.6B",
    path: "~/AZARK/models/Qwen3-0.6B",
    ollama: "qwen3:0.6b",
  },
];

interface EmployeeRolePreset {
  id: string;
  label: { en: string; fa: string };
  tag: string;
  domain: string;
  summary: { en: string; fa: string };
}

/**
 * Role-based quantized 1.7B employee presets minted from the Qwen3.8-27B teacher.
 * Selecting a preset seeds the student tag and target domain; both remain editable.
 */
const EMPLOYEE_ROLE_PRESETS: EmployeeRolePreset[] = [
  {
    id: "scribe",
    label: { en: "Scribe", fa: "منشی تحریریه" },
    tag: "azark-scribe:v1",
    domain: "persian_chat",
    summary: {
      en: "Persian editorial chat employee.",
      fa: "کارمند گفتگوی تحریریه فارسی.",
    },
  },
  {
    id: "operator",
    label: { en: "Operator", fa: "اپراتور ابزار" },
    tag: "azark-operator:v1",
    domain: "tool_json",
    summary: {
      en: "Structured tool and JSON execution employee.",
      fa: "کارمند اجرای ساختاریافته ابزار و JSON.",
    },
  },
  {
    id: "engineer",
    label: { en: "Engineer", fa: "مهندس کد و امنیت" },
    tag: "azark-engineer:v1",
    domain: "code_debug,security_guard",
    summary: {
      en: "Code debugging and security guard employee.",
      fa: "کارمند رفع اشکال کد و محافظ امنیتی.",
    },
  },
  {
    id: "core",
    label: { en: "Core", fa: "هسته عمومی" },
    tag: "azark-core:v1",
    domain: "all",
    summary: {
      en: "General-purpose core employee across all domains.",
      fa: "کارمند هسته عمومی در تمام دامنه‌ها.",
    },
  },
];

type LabTab = "harvest" | "train" | "eval";
type BusyAction = "harvest" | "export" | "train" | "eval" | "promote" | "rollback" | null;

interface TraceTableRow {
  id: string;
  trace: DistillationTrace;
}

interface EvalHistoryTableRow {
  id: string;
  evaluation: DistillationEvaluationResult;
}

const EVAL_SUITES: DistillationEvalSuite[] = ["persian_chat", "tool_json", "security_guard"];

const SUITE_LABELS: Record<DistillationEvalSuite, { en: string; fa: string }> = {
  persian_chat: { en: "Persian Chat", fa: "گفت‌وگوی فارسی" },
  tool_json: { en: "Tool JSON", fa: "ابزار JSON" },
  security_guard: { en: "Security Guard", fa: "محافظ امنیتی" },
};

interface NormalizedSuiteScore {
  suite: DistillationEvalSuite;
  candidate: number;
  baseline: number;
  delta: number;
  passed: boolean;
}

function numeric(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function normalizeSuiteScores(result: DistillationEvaluationResult | null): NormalizedSuiteScore[] {
  if (!result) return [];
  const source = result.suites ?? result.suite_scores;
  if (!source) return [];

  const rows: NormalizedSuiteScore[] = [];
  for (const suite of EVAL_SUITES) {
    let candidate: number | null = null;
    let baseline: number | null = null;
    let delta: number | null = null;
    let passed: boolean | undefined;

    if (Array.isArray(source)) {
      const match = source.find((item) => {
        const key = item as { suite?: unknown; name?: unknown; domain?: unknown };
        return String(key.suite ?? key.name ?? key.domain ?? "") === suite;
      }) as (DistillationSuiteScore & { name?: string; domain?: string }) | undefined;
      if (match) {
        candidate = numeric(match.candidate ?? match.candidate_score);
        baseline = numeric(match.baseline ?? match.baseline_score);
        delta = numeric(match.delta);
        passed = typeof match.passed === "boolean" ? match.passed : undefined;
      }
    } else {
      const row = source[suite] as Partial<DistillationSuiteScore> | undefined;
      if (row) {
        candidate = numeric(row.candidate ?? row.candidate_score);
        baseline = numeric(row.baseline ?? row.baseline_score);
        delta = numeric(row.delta);
        passed = typeof row.passed === "boolean" ? row.passed : undefined;
      }
    }

    if (candidate === null && baseline === null) continue;
    const candidateScore = candidate ?? 0;
    const baselineScore = baseline ?? 0;
    rows.push({
      suite,
      candidate: candidateScore,
      baseline: baselineScore,
      delta: delta ?? Number((candidateScore - baselineScore).toFixed(4)),
      passed: passed ?? candidateScore >= baselineScore,
    });
  }
  return rows;
}

function scorePercent(value: number): number {
  const pct = value <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, pct));
}

function scoreLabel(value: number): string {
  return value.toFixed(3);
}

function trainingStatus(status?: string): ProcessTimelineStatus {
  const normalized = (status ?? "").toLowerCase();
  if (normalized.includes("fail") || normalized.includes("error") || normalized.includes("abort")) {
    return "failed";
  }
  if (normalized.includes("run") || normalized.includes("train") || normalized.includes("active")) {
    return "active";
  }
  if (normalized.includes("complete") || normalized.includes("success") || normalized.includes("done")) {
    return "complete";
  }
  if (normalized.includes("queue") || normalized.includes("pending")) return "pending";
  return "event";
}

function normalizeDomainStats(status: DistillationStatus | null): Array<{
  domain: DistillationDomain;
  total: number;
  accepted: number;
  rejected: number;
}> {
  const base = DOMAINS.map((domain) => ({ domain, total: 0, accepted: 0, rejected: 0 }));
  if (!status) return base;

  if (Array.isArray(status.by_domain)) {
    for (const row of status.by_domain) {
      const key = row.domain as DistillationDomain;
      const target = base.find((item) => item.domain === key);
      if (!target) continue;
      target.total = Number(row.total ?? 0);
      target.accepted = Number(row.accepted ?? 0);
      target.rejected = Number(row.rejected ?? 0);
    }
    return base;
  }

  const map = status.domains ?? {};
  for (const domain of DOMAINS) {
    const row = map[domain] ?? {};
    const target = base.find((item) => item.domain === domain);
    if (!target) continue;
    target.total = Number(row.total ?? 0);
    target.accepted = Number(row.accepted ?? 0);
    target.rejected = Number(row.rejected ?? 0);
  }
  return base;
}

function traceText(value: string | undefined, max = 140): string {
  const text = (value ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "—";
  return text.length > max ? `${text.slice(0, max)}...` : text;
}

export default function DistillationLabPanel() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [status, setStatus] = useState<DistillationStatus | null>(null);
  const [traces, setTraces] = useState<DistillationTrace[]>([]);
  const [trainingRuns, setTrainingRuns] = useState<DistillationTrainingRun[]>([]);
  const [evalHistory, setEvalHistory] = useState<DistillationEvaluationResult[]>([]);
  const [evalResult, setEvalResult] = useState<DistillationEvaluationResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<BusyAction>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [tab, setTab] = useState<LabTab>("harvest");
  const [domain, setDomain] = useState<DistillationDomain>("persian_chat");
  const [count, setCount] = useState<number>(8);

  const [baseModelPath, setBaseModelPath] = useState<string>(DEFAULT_BASE_MODEL_PATH);
  const [ollamaBaseModel, setOllamaBaseModel] = useState<string>(DEFAULT_OLLAMA_BASE_MODEL);
  const [studentTag, setStudentTag] = useState<string>("azark-student:v1");
  const [employeeRole, setEmployeeRole] = useState<string>("");
  const [targetDomain, setTargetDomain] = useState<string>("all");
  const [employeeRolesCatalog, setEmployeeRolesCatalog] = useState<EmployeeRolesCatalog>({});
  const [epochs, setEpochs] = useState<number>(1);
  const [loraRank, setLoraRank] = useState<number>(16);
  const [maxSeqLen, setMaxSeqLen] = useState<number>(1024);
  const [dryRun, setDryRun] = useState<boolean>(true);

  const [candidateModel, setCandidateModel] = useState<string>("azark-student:v1");
  const [baselineModel, setBaselineModel] = useState<string>(DEFAULT_BASELINE_MODEL);
  const [sampleLimit, setSampleLimit] = useState<number>(12);
  const [ownerConfirmed, setOwnerConfirmed] = useState<boolean>(false);

  const refreshTrainingRuns = useCallback(async () => {
    try {
      const response = await getTrainingRunsResponse();
      setTrainingRuns(
        Array.isArray(response.runs)
          ? response.runs
          : Array.isArray(response.items)
            ? response.items
            : []
      );
      setEmployeeRolesCatalog(response.employee_roles ?? {});
    } catch {
      setTrainingRuns([]);
    }
  }, []);

  const refreshEvalHistory = useCallback(async () => {
    try {
      const history = await getEvaluationHistory(8);
      setEvalHistory(history);
    } catch {
      setEvalHistory([]);
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [statusRes, traceRes] = await Promise.all([
        fetchDistillationStatus(),
        fetchDistillationTraces({ limit: 8, acceptedOnly: true }),
      ]);
      setStatus(statusRes);
      setTraces(Array.isArray(traceRes) ? traceRes : []);
      setError(null);
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : isFa
            ? "سرویس تقطیر در دسترس نیست."
            : "Distillation service is unavailable."
      );
    } finally {
      setLoading(false);
    }
    await Promise.all([refreshTrainingRuns(), refreshEvalHistory()]);
  }, [isFa, refreshTrainingRuns, refreshEvalHistory]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void load();
    }, 0);
    return () => clearTimeout(timer);
  }, [load]);

  const rolePresets = useMemo(
    () =>
      EMPLOYEE_ROLE_PRESETS.map((preset) => {
        const live = employeeRolesCatalog[preset.id];
        return {
          ...preset,
          tag: live?.default_tag || preset.tag,
          domain:
            Array.isArray(live?.domains) && live.domains.length > 0
              ? live.domains.join(",")
              : preset.domain,
        };
      }),
    [employeeRolesCatalog]
  );
  const domainStats = useMemo(() => normalizeDomainStats(status), [status]);
  const suiteScores = useMemo(() => normalizeSuiteScores(evalResult), [evalResult]);
  const total = status?.total_traces ?? 0;
  const accepted = status?.accepted_traces ?? 0;
  const rejected = status?.rejected_traces ?? 0;
  const passedGate = evalResult?.passed_gate ?? evalResult?.gate_passed ?? false;
  const evalId = evalResult?.eval_id ?? evalResult?.id ?? "";
  const traceRows = useMemo<TraceTableRow[]>(
    () =>
      traces.map((trace, index) => ({
        id: String(
          trace.trace_id ??
            trace.id ??
            `${trace.domain ?? "trace"}-${trace.created_at ?? trace.timestamp ?? index}`
        ),
        trace,
      })),
    [traces]
  );
  const evalHistoryRows = useMemo<EvalHistoryTableRow[]>(
    () =>
      evalHistory.map((evaluation, index) => ({
        id: String(
          evaluation.eval_id ?? evaluation.id ?? `${evaluation.created_at ?? "evaluation"}-${index}`
        ),
        evaluation,
      })),
    [evalHistory]
  );
  const traceColumns = useMemo<DataTableColumn<TraceTableRow>[]>(
    () => [
      {
        key: "domain",
        header: isFa ? "دامنه" : "Domain",
        sortValue: (row) => row.trace.domain ?? "",
        render: (row) => {
          const value = row.trace.domain ?? "—";
          const label =
            value === "persian_chat" || value === "tool_json" || value === "code_debug"
              ? isFa
                ? DOMAIN_LABELS[value].fa
                : DOMAIN_LABELS[value].en
              : value;
          return <StatusBadge tone="neutral">{label}</StatusBadge>;
        },
        width: "9rem",
      },
      {
        key: "trace_id",
        header: isFa ? "شناسه" : "Trace",
        sortValue: (row) => row.id,
        render: (row) => (
          <span dir="ltr" className="font-mono text-[10px]">{row.trace.trace_id || row.trace.id || "—"}</span>
        ),
        width: "9rem",
      },
      {
        key: "content",
        header: isFa ? "محتوا" : "Content",
        render: (row) => (
          <details className="max-w-full">
            <summary className="max-w-full cursor-pointer truncate text-xs text-ink-secondary focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary">
              {traceText(row.trace.prompt || row.trace.response)}
            </summary>
            <div className="mt-2 space-y-2 whitespace-normal text-xs">
              {row.trace.prompt && (
                <p className="whitespace-pre-wrap break-words">
                  <strong>{isFa ? "درخواست:" : "Prompt:"}</strong> {row.trace.prompt}
                </p>
              )}
              {row.trace.response && (
                <p className="whitespace-pre-wrap break-words">
                  <strong>{isFa ? "پاسخ:" : "Response:"}</strong> {row.trace.response}
                </p>
              )}
              {row.trace.rejection_reason && (
                <p className="whitespace-pre-wrap break-words text-accent-warning">
                  <strong>{isFa ? "دلیل:" : "Reason:"}</strong> {row.trace.rejection_reason}
                </p>
              )}
            </div>
          </details>
        ),
      },
      {
        key: "models",
        header: isFa ? "مدل‌ها" : "Models",
        render: (row) => (
          <span dir="ltr" className="text-[10px]">
            {row.trace.teacher_model || "—"} → {row.trace.student_model || "—"}
          </span>
        ),
        narrowHide: true,
      },
      {
        key: "score",
        header: isFa ? "امتیاز" : "Score",
        sortValue: (row) => row.trace.score ?? -1,
        numeric: true,
        render: (row) => (
          <span className="font-mono text-[10px] tabular-nums">
            {row.trace.score == null ? "—" : row.trace.score.toFixed(3)}
          </span>
        ),
        width: "5rem",
      },
    ],
    [isFa]
  );
  const evalHistoryColumns = useMemo<DataTableColumn<EvalHistoryTableRow>[]>(
    () => [
      {
        key: "eval_id",
        header: isFa ? "شناسه ارزیابی" : "Evaluation",
        sortValue: (row) => row.id,
        render: (row) => <span dir="ltr" className="font-mono text-[10px]">{row.id}</span>,
        width: "9rem",
      },
      {
        key: "candidate_model",
        header: isFa ? "کاندید" : "Candidate",
        sortValue: (row) => row.evaluation.candidate_model ?? "",
        render: (row) => <span dir="ltr" className="text-[10px]">{row.evaluation.candidate_model || "—"}</span>,
      },
      {
        key: "baseline_model",
        header: isFa ? "پایه" : "Baseline",
        sortValue: (row) => row.evaluation.baseline_model ?? "",
        render: (row) => <span dir="ltr" className="text-[10px]">{row.evaluation.baseline_model || "—"}</span>,
        narrowHide: true,
      },
      {
        key: "gate",
        header: isFa ? "دروازه" : "Gate",
        sortValue: (row) => {
          const gate = row.evaluation.passed_gate ?? row.evaluation.gate_passed;
          return gate == null ? -1 : gate ? 1 : 0;
        },
        numeric: true,
        render: (row) => {
          const passed = row.evaluation.passed_gate ?? row.evaluation.gate_passed;
          if (passed == null) {
            return <StatusBadge tone="neutral">{isFa ? "نامشخص" : "Unreported"}</StatusBadge>;
          }
          return (
            <StatusBadge tone={passed ? "emerald" : "rose"}>
              {passed ? (isFa ? "پذیرفته" : "Passed") : (isFa ? "ردشده" : "Failed")}
            </StatusBadge>
          );
        },
        width: "7rem",
      },
      {
        key: "created_at",
        header: isFa ? "ثبت‌شده" : "Recorded",
        sortValue: (row) => row.evaluation.created_at ?? "",
        render: (row) => <span dir="ltr" className="font-mono text-[10px]">{row.evaluation.created_at || "—"}</span>,
        narrowHide: true,
      },
    ],
    [isFa]
  );
  const trainingStages = useMemo<ProcessTimelineStage[]>(
    () =>
      trainingRuns.map((run, index) => {
        const loss = run.metrics?.train_loss ?? run.loss ?? run.final_loss ?? run.train_loss;
        const peakVram = run.metrics?.peak_vram_mb ?? run.peak_vram_mb ?? run.peak_vram;
        const outputTag = run.student_tag ?? run.output_tag ?? run.output_model ?? run.output_dir;
        const status = trainingStatus(run.status ?? (run.dry_run ? "dry-run" : undefined));
        const description = [
          run.run_id || run.id,
          run.domain,
          typeof loss === "number" ? `${isFa ? "زیان" : "Loss"} ${loss.toFixed(4)}` : null,
          typeof peakVram === "number" ? `${isFa ? "اوج VRAM" : "Peak VRAM"} ${peakVram.toFixed(0)} MB` : null,
          run.error || run.message,
        ].filter(Boolean).join(" · ");
        return {
          id: String(run.run_id || run.id || `${outputTag ?? "training"}-${index}`),
          label: String(outputTag || run.domain || run.run_id || run.id || (isFa ? "اجرای آموزش" : "Training run")),
          status,
          statusLabel: run.status || (run.dry_run ? (isFa ? "اعتبارسنجی خشک" : "Dry run") : (isFa ? "ثبت‌نشده" : "Unreported")),
          description: description || undefined,
          timestamp: run.completed_at || run.finished_at || run.started_at || run.created_at || null,
        };
      }),
    [isFa, trainingRuns]
  );

  const handleHarvest = async () => {
    setBusyAction("harvest");
    setNotice(null);
    try {
      const res = await harvestDistillationBatch({ domain, count });
      setNotice(
        isFa
          ? `برداشت انجام شد: ${res.accepted ?? 0} پذیرفته، ${res.rejected ?? 0} رد شده.`
          : `Harvest complete: ${res.accepted ?? 0} accepted, ${res.rejected ?? 0} rejected.`
      );
      await load();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "برداشت ناموفق بود." : "Harvest failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleExport = async () => {
    setBusyAction("export");
    setNotice(null);
    try {
      const res = await exportDistillationDataset({ acceptedOnly: true, format: "chatml_jsonl" });
      const outPath = res.export_path || res.path || "ChatML JSONL";
      setNotice(
        isFa
          ? `خروجی آماده شد: ${outPath}`
          : `Export ready: ${outPath}`
      );
      await load();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "خروجی‌گیری ناموفق بود." : "Export failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSelectEmployeeRole = (preset: EmployeeRolePreset) => {
    setEmployeeRole(preset.id);
    setStudentTag(preset.tag);
    setTargetDomain(preset.domain);
  };

  const handleStartTraining = async () => {
    setBusyAction("train");
    setNotice(null);
    setError(null);
    try {
      const res = await startStudentTraining({
        base_model_path: baseModelPath.trim(),
        ollama_base_model: ollamaBaseModel.trim(),
        student_tag: studentTag.trim(),
        ...(employeeRole ? { employee_role: employeeRole } : {}),
        ...(targetDomain.trim() ? { domain: targetDomain.trim() } : {}),
        epochs,
        lora_r: loraRank,
        max_seq_len: maxSeqLen,
        dry_run: dryRun,
      });
      const runId = res.run_id || res.id || "—";
      setNotice(
        isFa
          ? `آموزش آغاز شد: اجرا ${runId} (${res.status || (dryRun ? "اعتبارسنجی خشک" : "در حال اجرا")}).`
          : `Training started: run ${runId} (${res.status || (dryRun ? "dry-run" : "running")}).`
      );
      await Promise.all([refreshTrainingRuns(), refreshEvalHistory()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "آموزش ناموفق بود." : "Training failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRunEvaluation = async () => {
    setBusyAction("eval");
    setNotice(null);
    setError(null);
    try {
      const res = await runStudentEvaluation({
        candidate_model: candidateModel.trim(),
        baseline_model: baselineModel.trim(),
        sample_limit: sampleLimit,
      });
      setEvalResult(res);
      setOwnerConfirmed(false);
      const gatePassed = res.passed_gate ?? res.gate_passed ?? false;
      setNotice(
        isFa
          ? `ارزیابی کامل شد: ${gatePassed ? "دروازه پذیرفته شد" : "دروازه رد شد"}.`
          : `Evaluation complete: gate ${gatePassed ? "passed" : "failed"}.`
      );
      await refreshEvalHistory();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "ارزیابی ناموفق بود." : "Evaluation failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handlePromote = async () => {
    if (!evalId || !passedGate || !ownerConfirmed) return;
    setBusyAction("promote");
    setNotice(null);
    setError(null);
    try {
      const res = await promoteStudentModel({ eval_id: evalId, owner_approved: true });
      setNotice(
        isFa
          ? `مدل دانش‌آموز ارتقا یافت: ${res.student_model || candidateModel}.`
          : `Student model promoted: ${res.student_model || candidateModel}.`
      );
      setOwnerConfirmed(false);
      await Promise.all([load(), refreshEvalHistory()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "ارتقا ناموفق بود." : "Promotion failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRollback = async () => {
    setBusyAction("rollback");
    setNotice(null);
    setError(null);
    try {
      const res = await rollbackStudentModel();
      setNotice(
        isFa
          ? `بازگشت به مدل پایه انجام شد: ${res.student_model || res.baseline_model || baselineModel}.`
          : `Rollback complete: ${res.student_model || res.baseline_model || baselineModel}.`
      );
      setOwnerConfirmed(false);
      await Promise.all([load(), refreshEvalHistory()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : isFa ? "بازگشت ناموفق بود." : "Rollback failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const tabButton = (value: LabTab, icon: React.ReactNode, label: string) => {
    const active = tab === value;
    return (
      <button
        type="button"
        aria-pressed={active}
        onClick={() => setTab(value)}
        className={cn(
          "inline-flex min-h-9 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
          active
            ? "bg-accent-warning/10 text-accent-warning border border-accent-warning/40"
            : "text-ink-secondary hover:text-ink-primary hover:bg-surface-elevated border border-transparent"
        )}
      >
        {icon}
        <span>{label}</span>
      </button>
    );
  };

  return (
    <SurfaceCard
      padding="md"
      dir={isFa ? "rtl" : "ltr"}
      className="space-y-4 rounded-xl border border-border-subtle bg-surface"
    >
      <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <FlaskConical className="h-4 w-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-foreground">
              {isFa ? "آزمایشگاه تقطیر دانش (Teacher → Student)" : "Distillation Lab (Teacher → Student)"}
            </h3>
          </div>
          <p className="text-xs text-ink-secondary">
            {isFa
              ? "برداشت ایمن ردپاهای استاد ۲۷B، آموزش QLoRA دانش‌آموز، و دروازه ارزیابی/ارتقای مالکانه."
              : "Safe 27B teacher trace harvesting, QLoRA student training, and owner-gated evaluation/promotion."}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone={status ? "emerald" : "neutral"} dot>
            {status ? (isFa ? "سرویس آماده" : "PIPELINE READY") : isFa ? "آفلاین/نامشخص" : "OFFLINE/UNKNOWN"}
          </StatusBadge>
          <ActionButton type="button" size="sm" onClick={() => void load()} disabled={loading || busyAction !== null}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            <span>{isFa ? "به‌روزرسانی" : "Refresh"}</span>
          </ActionButton>
        </div>
      </div>

      {error && <InlineAlert message={error} onRetry={() => void load()} />}
      {notice && (
        <div className="rounded-lg border border-emerald-400/30 bg-emerald-500/10 px-3 py-2 text-xs text-primary">
          {notice}
        </div>
      )}

      <div className="flex flex-wrap gap-1 rounded-lg border border-border-subtle bg-canvas p-1">
        {tabButton("harvest", <Database className="h-3.5 w-3.5" />, isFa ? "برداشت و خروجی" : "Harvest & Export")}
        {tabButton(
          "train",
          <GraduationCap className="h-3.5 w-3.5" />,
          isFa ? "آموزش دانش‌آموز (QLoRA)" : "Train Student (QLoRA)"
        )}
        {tabButton(
          "eval",
          <Gauge className="h-3.5 w-3.5" />,
          isFa ? "ارزیابی و ارتقا" : "Eval Gate & Promote"
        )}
      </div>

      {tab === "harvest" && (
        <>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            <div className="rounded-lg border border-border-subtle bg-canvas p-3">
              <div className="text-[10px] text-ink-muted">{isFa ? "استاد (Teacher)" : "Teacher"}</div>
              <div dir="ltr" className="mt-1 truncate font-mono text-xs text-foreground">
                {status?.teacher_model || "Qwen3.8-27B (AirLLM 4-bit)"}
              </div>
            </div>
            <div className="rounded-lg border border-border-subtle bg-canvas p-3">
              <div className="text-[10px] text-ink-muted">{isFa ? "دانش‌آموز (Student)" : "Student"}</div>
              <div dir="ltr" className="mt-1 truncate font-mono text-xs text-foreground">
                {status?.student_model || DEFAULT_BASELINE_MODEL}
              </div>
            </div>
            <div className="rounded-lg border border-border-subtle bg-canvas p-3">
              <div className="text-[10px] text-ink-muted">{isFa ? "شمارنده ردپاها" : "Trace Counts"}</div>
              <div className="mt-1 flex items-center gap-2 font-sans text-xs tabular-nums">
                <span className="text-foreground">{isFa ? `کل ${total}` : `Total ${total}`}</span>
                <span className="text-emerald-300">{isFa ? `پذیرفته ${accepted}` : `Accepted ${accepted}`}</span>
                <span className="text-rose-300">{isFa ? `رد ${rejected}` : `Rejected ${rejected}`}</span>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {domainStats.map((row) => (
              <div key={row.domain} className="rounded-lg border border-border-subtle bg-canvas p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-foreground">
                    {isFa ? DOMAIN_LABELS[row.domain].fa : DOMAIN_LABELS[row.domain].en}
                  </span>
                  <span className="font-mono text-[10px] text-ink-muted">{row.domain}</span>
                </div>
                <div className="mt-2 flex items-center gap-3 font-sans text-[11px] tabular-nums">
                  <span className="text-ink-secondary">{isFa ? `کل ${row.total}` : `T ${row.total}`}</span>
                  <span className="text-emerald-300">{isFa ? `قبول ${row.accepted}` : `A ${row.accepted}`}</span>
                  <span className="text-rose-300">{isFa ? `رد ${row.rejected}` : `R ${row.rejected}`}</span>
                </div>
              </div>
            ))}
          </div>

          <div className="flex flex-col gap-3 rounded-lg border border-border-subtle bg-canvas p-3 lg:flex-row lg:items-end lg:justify-between">
            <div className="flex flex-wrap items-end gap-3">
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "دامنه برداشت" : "Harvest Domain"}</div>
                <select
                  value={domain}
                  onChange={(e) => setDomain(e.target.value as DistillationDomain)}
                  className="h-9 rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {DOMAINS.map((d) => (
                    <option key={d} value={d}>
                      {isFa ? DOMAIN_LABELS[d].fa : DOMAIN_LABELS[d].en}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "تعداد نمونه" : "Sample Count"}</div>
                <select
                  value={count}
                  onChange={(e) => setCount(Number(e.target.value))}
                  className="h-9 rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {[4, 8, 16, 32].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
            </div>
            <SplitButton
              label={
                busyAction === "harvest"
                  ? (isFa ? "در حال برداشت…" : "Harvesting…")
                  : (isFa ? "برداشت نمونه" : "Harvest sample batch")
              }
              icon={<Play className={cn("h-3.5 w-3.5", busyAction === "harvest" && "animate-pulse")} />}
              onPrimary={() => void handleHarvest()}
              disabled={busyAction !== null}
              items={[
                {
                  id: "export",
                  label: isFa ? "خروجی ChatML JSONL" : "Export ChatML JSONL",
                  description: isFa ? "فقط ردپاهای پذیرفته‌شده" : "Accepted traces only",
                },
              ]}
              onSelect={(item) => {
                if (item.id === "export") void handleExport();
              }}
              menuLabel={isFa ? "اقدامات برداشت" : "Harvest actions"}
              groupLabel={isFa ? "برداشت و خروجی ردپا" : "Trace harvest and export"}
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-xs font-medium text-foreground">
                <Database className="h-3.5 w-3.5 text-primary" />
                <span>{isFa ? "آخرین ردپاهای پذیرفته‌شده" : "Recent Accepted Traces"}</span>
              </div>
              <span className="text-[10px] text-ink-muted">
                {isFa ? "فقط نمونه‌های پذیرفته‌شده" : "Accepted only"}
              </span>
            </div>
            <DataTable
              data={traceRows}
              columns={traceColumns}
              getRowId={(row) => row.id}
              pageSize={8}
              selectable={false}
              maxHeight={340}
              locale={isFa ? "fa" : "en"}
              noun={isFa ? ["ردپا", "ردپاها"] : ["trace", "traces"]}
              caption={isFa ? "ردپاهای پذیرفته‌شده" : "Accepted distillation traces"}
              empty={isFa ? "هنوز ردپای پذیرفته‌شده‌ای ثبت نشده است." : "No accepted traces recorded yet."}
            />
          </div>
        </>
      )}

      {tab === "train" && (
        <div className="space-y-3">
          <div className="space-y-3 rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <GraduationCap className="h-3.5 w-3.5 text-amber-400" />
              <span>{isFa ? "آموزش دانش‌آموز (QLoRA 4GB)" : "Train Student (QLoRA 4GB)"}</span>
            </div>
            <div className="space-y-2 rounded-lg border border-border-subtle bg-surface p-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-[10px] font-medium uppercase tracking-wide text-ink-muted">
                  {isFa ? "انتخاب نقش کارمند" : "Employee Role Selector"}
                </div>
                <span dir="ltr" className="font-mono text-[9px] text-ink-muted">
                  Qwen3.8-27B → 1.7B · Q4_K_M
                </span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
                {rolePresets.map((preset) => {
                  const active = employeeRole === preset.id;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => handleSelectEmployeeRole(preset)}
                      aria-pressed={active}
                      className={cn(
                        "rounded-lg border px-2.5 py-2 text-start transition-colors cursor-pointer",
                        active
                          ? "border-amber-400/60 bg-amber-500/10"
                          : "border-border-subtle bg-canvas hover:border-border-strong"
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-xs font-medium text-foreground">
                          {isFa ? preset.label.fa : preset.label.en}
                        </span>
                        <span dir="ltr" className="font-mono text-[9px] text-amber-300">
                          {preset.id}
                        </span>
                      </div>
                      <p className="mt-1 text-[10px] leading-snug text-ink-muted">
                        {isFa ? preset.summary.fa : preset.summary.en}
                      </p>
                      <div dir="ltr" className="mt-1.5 flex flex-wrap gap-1 font-mono text-[9px] text-ink-secondary">
                        <span className="rounded bg-surface-elevated px-1.5 py-0.5">{preset.tag}</span>
                        <span className="rounded bg-surface-elevated px-1.5 py-0.5">{preset.domain}</span>
                      </div>
                    </button>
                  );
                })}
              </div>
              <p className="text-[10px] text-ink-muted">
                {isFa
                  ? "با انتخاب نقش، برچسب دانش‌آموز و دامنه هدف پیش‌پر می‌شوند و ویرایش دستی آزاد است."
                  : "Selecting a role pre-fills the student tag and target domain; manual editing stays available."}
              </p>
            </div>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "مدل پایه" : "Base Model"}</div>
                <select
                  dir="ltr"
                  value={baseModelPath}
                  onChange={(e) => {
                    const preset = BASE_MODEL_PRESETS.find((item) => item.path === e.target.value);
                    setBaseModelPath(e.target.value);
                    if (preset) setOllamaBaseModel(preset.ollama);
                  }}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {BASE_MODEL_PRESETS.map((preset) => (
                    <option key={preset.path} value={preset.path}>
                      {preset.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "مدل پایه Ollama" : "Ollama Base Model"}</div>
                <input
                  type="text"
                  dir="ltr"
                  value={ollamaBaseModel}
                  onChange={(e) => setOllamaBaseModel(e.target.value)}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                />
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "برچسب دانش‌آموز" : "Student Tag"}</div>
                <input
                  type="text"
                  dir="ltr"
                  value={studentTag}
                  onChange={(e) => setStudentTag(e.target.value)}
                  placeholder="azark-student:v1"
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                />
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">
                  {isFa ? "دامنه هدف (با کاما جدا کنید)" : "Target Domain(s)"}
                </div>
                <input
                  type="text"
                  dir="ltr"
                  value={targetDomain}
                  onChange={(e) => setTargetDomain(e.target.value)}
                  placeholder="all"
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                />
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "دوره‌های آموزش" : "Epochs"}</div>
                <select
                  value={epochs}
                  onChange={(e) => setEpochs(Number(e.target.value))}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {[1, 2, 3, 4].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "رتبه LoRA" : "LoRA Rank"}</div>
                <select
                  value={loraRank}
                  onChange={(e) => setLoraRank(Number(e.target.value))}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {[4, 8, 16, 32, 64].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "حداکثر طول دنباله" : "Max Sequence Length"}</div>
                <select
                  value={maxSeqLen}
                  onChange={(e) => setMaxSeqLen(Number(e.target.value))}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {[512, 1024, 2048].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="flex items-center gap-2 text-xs text-ink-secondary">
                <input
                  type="checkbox"
                  checked={dryRun}
                  onChange={(e) => setDryRun(e.target.checked)}
                  className="h-4 w-4 rounded border-border-strong bg-surface accent-amber-400"
                />
                <span>{isFa ? "اعتبارسنجی خشک (Dry-Run)" : "Dry-Run Validation"}</span>
              </label>
              <ActionButton
                type="button"
                size="sm"
                onClick={() => void handleStartTraining()}
                disabled={busyAction !== null || !baseModelPath.trim() || !studentTag.trim()}
              >
                <Play className={cn("h-3.5 w-3.5", busyAction === "train" && "animate-pulse")} />
                <span>{isFa ? "شروع آموزش" : "Start Training"}</span>
              </ActionButton>
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <Gauge className="h-3.5 w-3.5 text-primary" />
              <span>{isFa ? "اجراهای اخیر آموزش" : "Recent Training Runs"}</span>
            </div>
            <ProcessTimeline
              stages={trainingStages}
              ariaLabel={isFa ? "خط زمانی اجراهای آموزش" : "Training run timeline"}
              emptyMessage={isFa ? "هیچ اجرای آموزشی ثبت نشده است." : "No training runs recorded yet."}
            />
          </div>
        </div>
      )}

      {tab === "eval" && (
        <div className="space-y-3">
          <div className="space-y-3 rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <Gauge className="h-3.5 w-3.5 text-amber-400" />
              <span>{isFa ? "دروازه ارزیابی (AZK-R15)" : "Evaluation Gate (AZK-R15)"}</span>
            </div>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "مدل کاندید" : "Candidate Model"}</div>
                <input
                  type="text"
                  dir="ltr"
                  list="distillation-candidate-models"
                  value={candidateModel}
                  onChange={(e) => setCandidateModel(e.target.value)}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                />
                <datalist id="distillation-candidate-models">
                  {Array.from(
                    new Set(
                      [
                        candidateModel,
                        studentTag,
                        ...trainingRuns
                          .map((run) => run.output_tag ?? run.output_model ?? run.student_tag ?? "")
                          .filter(Boolean),
                      ].filter(Boolean)
                    )
                  ).map((tag) => (
                    <option key={tag} value={tag} />
                  ))}
                </datalist>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "مدل پایه" : "Baseline Model"}</div>
                <input
                  type="text"
                  dir="ltr"
                  list="distillation-baseline-models"
                  value={baselineModel}
                  onChange={(e) => setBaselineModel(e.target.value)}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 font-mono text-xs text-foreground outline-none focus:border-amber-400/50"
                />
                <datalist id="distillation-baseline-models">
                  {Array.from(
                    new Set([baselineModel, status?.student_model, DEFAULT_BASELINE_MODEL].filter(Boolean))
                  ).map((tag) => (
                    <option key={String(tag)} value={String(tag)} />
                  ))}
                </datalist>
              </label>
              <label className="space-y-1">
                <div className="text-[10px] text-ink-muted">{isFa ? "محدودیت نمونه" : "Sample Limit"}</div>
                <select
                  value={sampleLimit}
                  onChange={(e) => setSampleLimit(Number(e.target.value))}
                  className="h-9 w-full rounded-md border border-border-subtle bg-surface px-2 text-xs text-foreground outline-none focus:border-amber-400/50"
                >
                  {[4, 8, 12, 24, 48].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              <SplitButton
                label={busyAction === "eval" ? (isFa ? "در حال ارزیابی…" : "Evaluating…") : isFa ? "اجرای بنچمارک" : "Run benchmark"}
                icon={<Gauge className={cn("h-3.5 w-3.5", busyAction === "eval" && "animate-pulse")} />}
                onPrimary={() => void handleRunEvaluation()}
                primaryDisabled={busyAction !== null || !candidateModel.trim() || !baselineModel.trim()}
                disabled={busyAction !== null}
                items={[
                  {
                    id: "refresh-history",
                    label: isFa ? "بازخوانی تاریخچه" : "Refresh evaluation history",
                    icon: <RefreshCw className="h-3.5 w-3.5" />,
                  },
                ]}
                onSelect={() => void refreshEvalHistory()}
                menuLabel={isFa ? "اقدامات ارزیابی" : "Evaluation actions"}
                groupLabel={isFa ? "کنترل ارزیابی" : "Evaluation controls"}
              />
            </div>
          </div>

          {evalResult && (
            <div className="space-y-3 rounded-lg border border-border-subtle bg-canvas p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge tone={passedGate ? "emerald" : "rose"} dot>
                    {passedGate
                      ? isFa
                        ? "دروازه پذیرفته شد"
                        : "GATE PASSED"
                      : isFa
                        ? "دروازه رد شد"
                        : "GATE FAILED"}
                  </StatusBadge>
                  <span dir="ltr" className="font-mono text-[10px] text-ink-muted">
                    {evalId || "—"}
                  </span>
                </div>
                <span dir="ltr" className="font-mono text-[10px] text-ink-muted">
                  {candidateModel} vs {baselineModel}
                </span>
              </div>

              {suiteScores.length === 0 ? (
                <div className="rounded-lg border border-border-subtle bg-surface p-3 text-xs text-ink-muted">
                  {isFa ? "امتیاز مجموعه‌ای بازگردانده نشد." : "No suite scores were returned."}
                </div>
              ) : (
                <div className="space-y-2.5">
                  {suiteScores.map((row) => {
                    const positive = row.delta >= 0;
                    return (
                      <div key={row.suite} className="space-y-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-medium text-foreground">
                            {isFa ? SUITE_LABELS[row.suite].fa : SUITE_LABELS[row.suite].en}
                          </span>
                          <div className="flex items-center gap-2">
                            <span dir="ltr" className="font-mono text-[10px] text-ink-muted tabular-nums">
                              {scoreLabel(row.candidate)} / {scoreLabel(row.baseline)}
                            </span>
                            <StatusBadge tone={positive ? "emerald" : "rose"}>
                              {positive ? `+${row.delta.toFixed(3)}` : row.delta.toFixed(3)}
                            </StatusBadge>
                          </div>
                        </div>
                        <div className="space-y-1">
                          <div className="flex items-center gap-2">
                            <span className="w-16 shrink-0 text-[9px] uppercase tracking-wide text-ink-muted">
                              {isFa ? "کاندید" : "Cand"}
                            </span>
                            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-elevated">
                              <div
                                className="h-full rounded-full bg-emerald-400"
                                style={{ width: `${scorePercent(row.candidate)}%` }}
                              />
                            </div>
                          </div>
                          <div className="flex items-center gap-2">
                            <span className="w-16 shrink-0 text-[9px] uppercase tracking-wide text-ink-muted">
                              {isFa ? "پایه" : "Base"}
                            </span>
                            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-elevated">
                              <div
                                className="h-full rounded-full bg-sky-400"
                                style={{ width: `${scorePercent(row.baseline)}%` }}
                              />
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              <div className="flex flex-col gap-3 rounded-lg border border-amber-400/25 bg-amber-500/10 p-2.5 md:flex-row md:items-center md:justify-between">
                <label className="flex items-start gap-2 text-[11px] text-accent-warning">
                  <input
                    type="checkbox"
                    checked={ownerConfirmed}
                    onChange={(e) => setOwnerConfirmed(e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-border-strong bg-surface accent-amber-400"
                  />
                  <span>
                    {isFa
                      ? "به‌عنوان مالک تأیید می‌کنم این ارتقا فقط بر پایه ارزیابی واقعی AZK-R15 انجام شود."
                      : "As owner, I confirm this promotion is backed by real AZK-R15 evaluation evidence."}
                  </span>
                </label>
                <div className="flex flex-wrap items-center gap-2">
                  <HoldToConfirm
                    label={isFa ? "ارتقای دانش‌آموز" : "Promote Student"}
                    holdingLabel={isFa ? "برای ارتقا نگه دارید" : "Keep holding to promote"}
                    doneLabel={isFa ? "ارتقا تأیید شد" : "Promotion confirmed"}
                    icon={<ShieldCheck className="h-3.5 w-3.5" />}
                    tone="accent"
                    duration={1500}
                    resetAfter={1200}
                    onConfirm={() => void handlePromote()}
                    disabled={busyAction !== null || !passedGate || !ownerConfirmed || !evalId}
                  />
                  <HoldToConfirm
                    label={isFa ? "بازگشت به مدل پایه" : "Rollback to baseline"}
                    holdingLabel={isFa ? "برای بازگشت نگه دارید" : "Keep holding to roll back"}
                    doneLabel={isFa ? "بازگشت تأیید شد" : "Rollback confirmed"}
                    icon={<RotateCcw className={cn("h-3.5 w-3.5", busyAction === "rollback" && "animate-pulse")} />}
                    tone="danger"
                    duration={1500}
                    resetAfter={1200}
                    onConfirm={() => void handleRollback()}
                    disabled={busyAction !== null}
                  />
                </div>
              </div>
            </div>
          )}

          <div className="space-y-2">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <Database className="h-3.5 w-3.5 text-primary" />
              <span>{isFa ? "تاریخچه ارزیابی" : "Evaluation History"}</span>
            </div>
            <DataTable
              data={evalHistoryRows}
              columns={evalHistoryColumns}
              getRowId={(row) => row.id}
              pageSize={8}
              selectable={false}
              maxHeight={340}
              locale={isFa ? "fa" : "en"}
              noun={isFa ? ["ارزیابی", "ارزیابی‌ها"] : ["evaluation", "evaluations"]}
              caption={isFa ? "تاریخچه ارزیابی" : "Distillation evaluation history"}
              empty={isFa ? "تاریخچه ارزیابی موجود نیست." : "No evaluation history recorded yet."}
            />
          </div>
        </div>
      )}

      <div className="flex items-start gap-2 rounded-lg border border-amber-400/25 bg-amber-500/10 p-2.5 text-[11px] text-accent-warning">
        <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" />
        <span>
          {isFa
            ? "دروازه امنیتی: ردگیری اسرار اجباری، نمونه‌گیری رد قطعی، توقف در ۸۲ درجه سانتی‌گراد، و ارتقای مدل فقط پس از ارزیابی واقعی AZK-R15."
            : "Safety gate: mandatory secret redaction, deterministic rejection sampling, 82C thermal pause, and AZK-R15 real evaluation before any student promotion."}
        </span>
      </div>
    </SurfaceCard>
  );
}
