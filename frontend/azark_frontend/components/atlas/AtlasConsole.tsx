"use client";

import React, { useState, useEffect, useCallback, useMemo, useRef } from "react";
import {
  Table2,
  Upload,
  Play,
  RefreshCw,
  ShieldCheck,
  Database,
  Cpu,
  CheckCircle2,
  AlertTriangle,
  Award,
  BookmarkPlus,
  Radio,
  Lock,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import { ActionButton, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import { DataStateBadge } from "@/components/ui/DataStateBadge";
import { DataTable, type DataTableColumn } from "@/components/data-table";
import {
  fetchAtlasDatasets,
  fetchAtlasExperimentDetail,
  fetchAtlasExperiments,
  fetchAtlasStatus,
  profileAtlasDataset,
  promoteAtlasExperimentToMemory,
  requestAtlasExperiment,
  uploadAtlasDataset,
} from "@/services/atlasApi";
import { resumeOperatorTask } from "@/services/operatorApi";
import { translateUiMessage } from "@/lib/ui/localeDictionary";
import {
  AtlasDatasetItem,
  AtlasEngineMode,
  AtlasExperimentDetailResponse,
  AtlasExperimentSummary,
  AtlasStatusResponse,
  TabularDatasetProfile,
  TabularProblemType,
} from "@/types/atlas";

interface AtlasConsoleProps {
  onOpenApprovalModal?: (requestId?: string) => void;
}

interface PendingRunRef {
  taskId: string;
  approvalId: string;
  experimentId: string;
}

export default function AtlasConsole({ onOpenApprovalModal }: AtlasConsoleProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const { subscribe } = useAzarkStreamControl();

  const [statusData, setStatusData] = useState<AtlasStatusResponse | null>(null);
  const [datasets, setDatasets] = useState<AtlasDatasetItem[]>([]);
  const [experiments, setExperiments] = useState<AtlasExperimentSummary[]>([]);
  const [selectedDataset, setSelectedDataset] = useState<string>("");
  const [profile, setProfile] = useState<TabularDatasetProfile | null>(null);
  const [selectedExpId, setSelectedExpId] = useState<string | null>(null);
  const [expDetail, setExpDetail] = useState<AtlasExperimentDetailResponse | null>(null);

  // Experiment Builder form state
  const [targetColumn, setTargetColumn] = useState<string>("");
  const [problemType, setProblemType] = useState<TabularProblemType>("auto");
  const [engineMode, setEngineMode] = useState<AtlasEngineMode>("autogluon_cpu");
  const [presets, setPresets] = useState<string>("medium_quality");
  const [timeLimit, setTimeLimit] = useState<number>(45);
  const [maxRamMib, setMaxRamMib] = useState<number>(3072);
  const [allowGpu, setAllowGpu] = useState<boolean>(false);
  const [tabpfnAck, setTabpfnAck] = useState<boolean>(false);

  // Live UI feedback
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isProfiling, setIsProfiling] = useState<boolean>(false);
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [isSubmittingExp, setIsSubmittingExp] = useState<boolean>(false);
  const [isResumingExp, setIsResumingExp] = useState<boolean>(false);
  const [isPromoting, setIsPromoting] = useState<boolean>(false);
  const [pendingRun, setPendingRun] = useState<PendingRunRef | null>(null);
  const [liveAtlasLog, setLiveAtlasLog] = useState<string[]>([]);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const pendingRunRef = useRef<PendingRunRef | null>(null);

  const experimentColumns = useMemo<DataTableColumn<AtlasExperimentSummary>[]>(
    () => [
      {
        key: "experiment_id",
        header: isFa ? "شناسه آزمایش" : "Experiment",
        width: "34%",
        sortValue: (experiment) => experiment.experiment_id,
        render: (experiment) => (
          <button
            type="button"
            dir="ltr"
            aria-pressed={selectedExpId === experiment.experiment_id}
            aria-label={
              isFa
                ? `نمایش جزئیات آزمایش ${experiment.experiment_id}`
                : `Inspect experiment ${experiment.experiment_id}`
            }
            onClick={() => setSelectedExpId(experiment.experiment_id)}
            className="max-w-full truncate rounded text-start font-mono text-[11px] font-semibold text-primary underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            {experiment.experiment_id}
          </button>
        ),
      },
      {
        key: "dataset_path",
        header: isFa ? "مجموعه‌داده" : "Dataset",
        narrowHide: true,
        sortValue: (experiment) => experiment.dataset_path,
        render: (experiment) => (
          <span dir="ltr" className="block truncate font-mono text-[10px] text-ink-secondary">
            {experiment.dataset_path}
          </span>
        ),
      },
      {
        key: "best_score",
        header: isFa ? "امتیاز" : "Score",
        align: "right",
        numeric: true,
        width: "5rem",
        sortValue: (experiment) => experiment.best_score ?? Number.NEGATIVE_INFINITY,
        render: (experiment) => (
          <span dir="ltr" className="font-mono text-[10px] text-ink-secondary">
            {typeof experiment.best_score === "number"
              ? experiment.best_score.toFixed(4)
              : translateUiMessage(experiment.status, isFa ? "fa" : "en")}
          </span>
        ),
      },
    ],
    [isFa, selectedExpId]
  );

  useEffect(() => {
    pendingRunRef.current = pendingRun;
  }, [pendingRun]);

  const loadAll = useCallback(async () => {
    try {
      const [st, ds, exps] = await Promise.all([
        fetchAtlasStatus(),
        fetchAtlasDatasets(),
        fetchAtlasExperiments(),
      ]);
      setStatusData(st);
      setDatasets(ds);
      setExperiments(exps);
      setSelectedDataset((prev) => prev || (ds[0]?.dataset_path ?? ""));
      setSelectedExpId((prev) => prev || (exps[0]?.experiment_id ?? null));
      setErrorMsg(null);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load ATLAS workspace.");
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => {
      void loadAll();
    }, 0);
    return () => clearTimeout(t);
  }, [loadAll]);

  const loadExperimentDetail = useCallback(async (expId: string) => {
    try {
      const detail = await fetchAtlasExperimentDetail(expId);
      setExpDetail(detail);
    } catch {
      setExpDetail(null);
    }
  }, []);

  useEffect(() => {
    if (!selectedExpId) {
      return;
    }
    const t = setTimeout(() => {
      void loadExperimentDetail(selectedExpId);
    }, 0);
    return () => clearTimeout(t);
  }, [selectedExpId, loadExperimentDetail]);

  const [prevSelectedExpId, setPrevSelectedExpId] = useState<string | null>(selectedExpId);
  if (selectedExpId !== prevSelectedExpId) {
    setPrevSelectedExpId(selectedExpId);
    if (!selectedExpId) {
      setExpDetail(null);
    }
  }

  const handleResumeApprovedRun = useCallback(
    async (taskId: string, expId: string) => {
      setIsResumingExp(true);
      setErrorMsg(null);
      setLiveAtlasLog((prev) => [
        `[${new Date().toTimeString().slice(0, 8)}] Approval granted -> launching isolated sandbox for ${expId}...`,
        ...prev.slice(0, 9),
      ]);
      try {
        const res = await resumeOperatorTask(taskId);
        if (res.task.state === "COMPLETED") {
          setSuccessMsg(
            isFa
              ? `آزمایش ${expId} با موفقیت در سندباکس ایزوله تکمیل شد.`
              : `Experiment ${expId} completed inside isolated tabular sandbox.`
          );
          setPendingRun(null);
          await loadAll();
          setSelectedExpId(expId);
          await loadExperimentDetail(expId);
        } else if (res.task.error_message) {
          setErrorMsg(res.task.error_message);
        }
      } catch (err: unknown) {
        setErrorMsg(err instanceof Error ? err.message : "Failed to resume approved experiment.");
      } finally {
        setIsResumingExp(false);
      }
    },
    [isFa, loadAll, loadExperimentDetail]
  );

  // Subscribe to live atlas.* and PolicyGate approval events
  useEffect(() => {
    return subscribe("*", (evt) => {
      if (evt.eventType.startsWith("atlas.")) {
        const ts = evt.timestamp.includes("T") ? evt.timestamp.split("T")[1].slice(0, 8) : evt.timestamp;
        setLiveAtlasLog((prev) => [
          `[${ts}] ${evt.eventType} ${JSON.stringify(evt.payload)}`,
          ...prev.slice(0, 11),
        ]);
        if (evt.eventType === "atlas.experiment.completed") {
          void loadAll();
          const expId = typeof evt.payload.experiment_id === "string" ? evt.payload.experiment_id : null;
          if (expId) {
            setSelectedExpId(expId);
            void loadExperimentDetail(expId);
          }
        }
      } else if (evt.eventType === "security.approval_approved" && pendingRunRef.current) {
        const approvedId = String(evt.payload.request_id || "");
        if (approvedId && approvedId === pendingRunRef.current.approvalId) {
          const { taskId, experimentId } = pendingRunRef.current;
          void handleResumeApprovedRun(taskId, experimentId);
        }
      } else if (evt.eventType === "security.approval_rejected" && pendingRunRef.current) {
        const rejectedId = String(evt.payload.request_id || "");
        if (rejectedId && rejectedId === pendingRunRef.current.approvalId) {
          setPendingRun(null);
          setErrorMsg(
            isFa
              ? "اجرای آزمایش توسط اپراتور در PolicyGate رد شد."
              : "Experiment execution was rejected at PolicyGate."
          );
        }
      }
    });
  }, [subscribe, loadAll, loadExperimentDetail, handleResumeApprovedRun, isFa]);

  const handleProfileDataset = async (dsPath: string, tgt?: string) => {
    if (!dsPath) return;
    setIsProfiling(true);
    setErrorMsg(null);
    try {
      const p = await profileAtlasDataset(dsPath, tgt);
      setProfile(p);
      setSelectedDataset(dsPath);
      if (!tgt && p.columns.length > 0) {
        setTargetColumn(p.columns[p.columns.length - 1]);
      }
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to profile dataset.");
    } finally {
      setIsProfiling(false);
    }
  };

  const handleFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIsUploading(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      const text = await file.text();
      const uploaded = await uploadAtlasDataset(file.name, text);
      setSelectedDataset(uploaded.dataset_path);
      setProfile(uploaded.profile);
      if (uploaded.profile.columns.length > 0) {
        setTargetColumn(uploaded.profile.columns[uploaded.profile.columns.length - 1]);
      }
      setSuccessMsg(
        isFa
          ? `فایل ${file.name} در فضای محلی ذخیره و پروفایل شد.`
          : `Uploaded and profiled ${file.name} locally.`
      );
      await loadAll();
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setIsUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleRequestExperiment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDataset || !targetColumn) {
      setErrorMsg(
        isFa
          ? "ابتدا دیتاست و ستون هدف (Target Column) را انتخاب کنید."
          : "Select a dataset and target column first."
      );
      return;
    }
    setIsSubmittingExp(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      const res = await requestAtlasExperiment({
        dataset_path: selectedDataset,
        target_column: targetColumn,
        problem_type: problemType,
        presets,
        time_limit_seconds: timeLimit,
        engine_mode: engineMode,
        max_ram_mib: maxRamMib,
        allow_gpu: allowGpu,
        tabpfn_license_acknowledged: tabpfnAck,
      });
      if (res.pending_approval_id) {
        setPendingRun({
          taskId: res.task.task_id,
          approvalId: res.pending_approval_id,
          experimentId: res.experiment_id,
        });
        setSuccessMsg(
          isFa
            ? `درخواست آزمایش ${res.experiment_id} در PolicyGate ثبت شد. برای شروع سندباکس، تاییدیه را امضا کنید.`
            : `Experiment ${res.experiment_id} paused at PolicyGate. Approve the grant modal to start execution.`
        );
        onOpenApprovalModal?.(res.pending_approval_id);
      }
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to submit ATLAS experiment.");
    } finally {
      setIsSubmittingExp(false);
    }
  };

  const handlePromoteSummary = async () => {
    if (!selectedExpId) return;
    setIsPromoting(true);
    setErrorMsg(null);
    try {
      await promoteAtlasExperimentToMemory(selectedExpId);
      setSuccessMsg(
        isFa
          ? `خلاصه آزمایش ${selectedExpId} با برچسب provenance در حافظه AZARK ثبت شد (بدون داده خام).`
          : `Promoted summary for ${selectedExpId} into AZARK Memory with provenance (zero raw rows).`
      );
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Memory promotion failed.");
    } finally {
      setIsPromoting(false);
    }
  };

  const usesTabpfn = engineMode === "tabpfn_fast" || engineMode === "autogluon_tabpfn_hybrid";

  if (isLoading && !statusData) {
    return (
      <div className="flex h-full items-center justify-center p-8 font-mono text-xs text-ink-secondary">
        <RefreshCw className="me-2 h-4 w-4 animate-spin text-primary" />
        LOADING ATLAS TABULAR WORKSPACE...
      </div>
    );
  }

  return (
    <div className="min-w-0 space-y-5 p-4 text-ink-primary sm:p-6">
      {/* Header */}
      <header className="flex flex-col gap-3 border border-border-subtle bg-surface p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <div dir="ltr" className="break-words font-mono text-[10px] uppercase text-ink-muted">
            INTELLIGENCE / ATLAS WORKFLOW · LOCAL-FIRST · ZERO-NETWORK SANDBOX
          </div>
          <div className="mt-1.5 flex min-w-0 items-center gap-2.5">
            <div className="shrink-0 border border-primary/35 bg-primary/10 p-2 text-primary">
              <Table2 className="h-4 w-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-lg font-semibold text-ink-primary">
                {isFa ? "اطلس — موتور تحلیل داده‌های جدولی" : "ATLAS — Tabular Intelligence Workspace"}
              </h2>
              <p className="text-xs text-ink-secondary">
                {isFa
                  ? "پروفایلینگ محلی، AutoGluon CPU-First و TabPFN v2 آفلاین در سندباکس ایزوله، میدان مدل‌ها و گزارش شواهد"
                  : "Local CSV profiling, isolated AutoGluon CPU-first & offline TabPFN v2 sandbox, Model Arena & evidence reports"}
              </p>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <DataStateBadge state={statusData?.data_state} labelPrefix={isFa ? "سندباکس" : "SANDBOX"} />
          <StatusBadge tone={statusData?.sandbox_ready ? "emerald" : "amber"} dot>
            <span dir="ltr">
              {statusData?.sandbox_ready
                ? statusData.sandbox_image || "azark-tabular-sandbox:v1"
                : isFa
                  ? "ایمیج ساخته نشده"
                  : "IMAGE NOT BUILT"}
            </span>
          </StatusBadge>
          <StatusBadge tone={statusData?.tabpfn_sandbox_ready ? "cyan" : "amber"} dot>
            {statusData?.tabpfn_sandbox_ready
              ? isFa
                ? "TabPFN v2 · آفلاین آماده"
                : "TabPFN v2 · OFFLINE READY"
              : isFa
                ? "TabPFN v2 · غیرفعال"
                : "TabPFN v2 · NOT READY"}
          </StatusBadge>
          <ActionButton type="button" size="sm" onClick={() => void loadAll()}>
            <RefreshCw className="h-3.5 w-3.5" />
            {isFa ? "به‌روزرسانی" : "Refresh"}
          </ActionButton>
        </div>
      </header>

      {errorMsg && <InlineAlert message={errorMsg} onRetry={() => void loadAll()} />}
      {successMsg && (
        <div className="flex items-center justify-between gap-2 border border-primary/40 bg-primary/10 px-4 py-2.5 font-mono text-xs text-primary">
          <span className="flex min-w-0 items-center gap-2 break-words">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            {successMsg}
          </span>
        </div>
      )}

      {/* Pending PolicyGate Banner */}
      {pendingRun && (
        <div className="flex flex-col gap-3 border border-accent-warning/45 bg-accent-warning/10 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 space-y-1 font-mono text-xs">
            <div className="flex items-center gap-2 font-semibold text-accent-warning">
              <Lock className="h-4 w-4 shrink-0" />
              {isFa
                ? `آزمایش ${pendingRun.experimentId} در انتظار تایید PolicyGate است`
                : `Experiment ${pendingRun.experimentId} awaiting PolicyGate authorization`}
            </div>
            <div dir="ltr" className="break-all text-[11px] text-ink-secondary tabular-nums">
              Task: {pendingRun.taskId} · Approval: {pendingRun.approvalId}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <ActionButton
              type="button"
              size="sm"
              onClick={() => onOpenApprovalModal?.(pendingRun.approvalId)}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {isFa ? "باز کردن تاییدیه" : "Review Approval"}
            </ActionButton>
            <ActionButton
              type="button"
              size="sm"
              disabled={isResumingExp}
              onClick={() => void handleResumeApprovedRun(pendingRun.taskId, pendingRun.experimentId)}
            >
              <Play className="h-3.5 w-3.5" />
              {isResumingExp
                ? isFa
                  ? "در حال اجرا در سندباکس..."
                  : "Running in Sandbox..."
                : isFa
                  ? "ادامه پس از تایید"
                  : "Resume Approved Run"}
            </ActionButton>
          </div>
        </div>
      )}

      {/* Row 1: Hardware Preflight, TabPFN v2 / Reflex & Workspace KPIs */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
        <SurfaceCard padding="md" className="min-w-0 border-border-subtle bg-surface">
          <div className="flex items-center justify-between font-mono text-[10px] text-ink-muted">
            <span>{isFa ? "بودجه رم میزبان" : "HOST RAM BUDGET"}</span>
            <Cpu className="h-3.5 w-3.5 shrink-0 text-primary" />
          </div>
          <div className="mt-2 font-mono text-lg font-bold tabular-nums text-ink-primary">
            <span dir="ltr">
              {statusData ? `${(statusData.ram_available_mib / 1024).toFixed(1)} GB` : "--"}
            </span>
            <span className="ms-1.5 text-[10px] font-normal text-ink-muted">
              {isFa ? "آزاد" : "free"}
            </span>
          </div>
          <p className="mt-1 font-mono text-[10px] text-ink-muted">
            {statusData?.cpu_budget_allowed
              ? isFa
                ? `آماده CPU-First (${statusData.recommended_cpu_threads} رشته)`
                : `CPU-First Ready (${statusData.recommended_cpu_threads} threads)`
              : statusData?.cpu_budget_reason || (isFa ? "در دسترس نیست" : "Unavailable")}
          </p>
        </SurfaceCard>

        <SurfaceCard padding="md" className="min-w-0 border-border-subtle bg-surface">
          <div className="flex items-center justify-between font-mono text-[10px] text-ink-muted">
            <span>{isFa ? "قفل GPU / AirLLM" : "GPU / AIRLLM LEASE"}</span>
            <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-primary" />
          </div>
          <div className="mt-2 font-mono text-lg font-bold tabular-nums">
            <span className={statusData?.gpu_lease_locked ? "text-accent-warning" : "text-primary"}>
              {statusData
                ? statusData.gpu_lease_locked
                  ? isFa
                    ? "قفل‌شده"
                    : "LOCKED"
                  : isFa
                    ? "آزاد"
                    : "FREE"
                : "--"}
            </span>
          </div>
          <p className="mt-1 font-mono text-[10px] tabular-nums text-ink-muted">
            {isFa ? "حافظه VRAM آزاد:" : "VRAM Free:"}{" "}
            <span dir="ltr">{statusData ? `${statusData.vram_free_mib} MiB` : "--"}</span>
          </p>
        </SurfaceCard>

        <SurfaceCard padding="md" className="min-w-0 border-border-subtle bg-surface">
          <div className="flex items-center justify-between font-mono text-[10px] text-ink-muted">
            <span>{isFa ? "موتور TabPFN v2 و رفلکس" : "TABPFN v2 & REFLEX"}</span>
            <Database className="h-3.5 w-3.5 shrink-0 text-primary" />
          </div>
          <div className="mt-2 font-mono text-lg font-bold tabular-nums">
            <span className={statusData?.tabpfn_sandbox_ready ? "text-primary" : "text-accent-warning"}>
              {statusData?.tabpfn_sandbox_ready
                ? isFa
                  ? "آماده آفلاین"
                  : "OFFLINE READY"
                : isFa
                  ? "نیازمند وزن‌ها"
                  : "UNAVAILABLE"}
            </span>
          </div>
          <p className="mt-1 truncate font-mono text-[10px] tabular-nums text-ink-muted">
            {statusData?.reflex_status
              ? isFa
                ? `رفلکس: ${statusData.reflex_status.labeled_rows}/${statusData.reflex_status.min_rows_for_ml} تعامل · ${statusData.tabpfn_classifier_cached && statusData.tabpfn_regressor_cached ? "Clf+Reg" : "Clf"}`
                : `Reflex: ${statusData.reflex_status.labeled_rows}/${statusData.reflex_status.min_rows_for_ml} rows · ${statusData.tabpfn_classifier_cached && statusData.tabpfn_regressor_cached ? "Clf+Reg" : "Clf"}`
              : isFa
                ? "وزن‌های Apache-2.0 کش‌شده"
                : "Cached Apache-2.0 checkpoints"}
          </p>
        </SurfaceCard>

        <SurfaceCard padding="md" className="min-w-0 border-border-subtle bg-surface">
          <div className="flex items-center justify-between font-mono text-[10px] text-ink-muted">
            <span>{isFa ? "دیتاست‌ها و آزمایش‌ها" : "DATASETS & ARTIFACTS"}</span>
            <Award className="h-3.5 w-3.5 shrink-0 text-primary" />
          </div>
          <div className="mt-2 font-mono text-lg font-bold tabular-nums text-ink-primary">
            {statusData?.datasets_count ?? 0}
            <span className="mx-1.5 text-xs font-normal text-ink-muted">/</span>
            <span className="text-primary">{statusData?.experiments_count ?? 0}</span>
          </div>
          <p dir="ltr" className="mt-1 truncate font-mono text-[10px] text-ink-muted">
            azark_workspace/datasets · artifacts/atlas
          </p>
        </SurfaceCard>
      </div>

      {/* Row 2: Dataset Workspace & Profiler (Left) + Experiment Builder (Right) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Dataset Workspace & Profiler */}
        <SurfaceCard padding="lg" className="min-w-0 space-y-4 border-border-subtle bg-surface lg:col-span-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <h3 className="font-mono text-xs font-bold uppercase tracking-wider text-ink-primary">
                {isFa ? "۱. فضای دیتاست و پروفایلر محلی" : "1. Dataset Workspace & Profiler"}
              </h3>
              <p className="font-mono text-[10px] text-ink-muted">
                {isFa
                  ? "داده خام (شامل proactive_feedback.csv و لاگ‌های XAUUSD/US30) کاملاً محلی می‌ماند"
                  : "Raw CSV/TSV (proactive_feedback.csv, XAUUSD/US30 logs) stays strictly local"}
              </p>
            </div>
            <div>
              <input
                ref={fileInputRef}
                type="file"
                accept=".csv,.tsv"
                onChange={handleFileSelected}
                className="hidden"
              />
              <ActionButton
                type="button"
                size="sm"
                disabled={isUploading}
                onClick={() => fileInputRef.current?.click()}
              >
                <Upload className="h-3.5 w-3.5" />
                {isUploading ? "..." : isFa ? "آپلود CSV/TSV" : "Upload CSV/TSV"}
              </ActionButton>
            </div>
          </div>

          {datasets.length > 0 ? (
            <div className="max-h-44 space-y-1.5 overflow-y-auto p-1">
              {datasets.map((ds) => {
                const isSelected = selectedDataset === ds.dataset_path;
                return (
                  <button
                    key={ds.dataset_path}
                    type="button"
                    onClick={() => void handleProfileDataset(ds.dataset_path)}
                    className={`flex w-full cursor-pointer items-center justify-between border p-2.5 text-start font-mono text-xs transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                      isSelected
                        ? "border-primary/55 bg-primary/10 text-ink-primary"
                        : "border-border-subtle bg-surface-subtle text-ink-secondary hover:border-border-strong hover:text-ink-primary"
                    }`}
                  >
                    <span dir="ltr" className="truncate font-semibold">
                      {ds.dataset_path}
                    </span>
                    <span dir="ltr" className="ms-2 shrink-0 text-[10px] tabular-nums text-ink-muted">
                      {(ds.file_size_bytes / 1024).toFixed(1)} KB
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="border border-dashed border-border-strong bg-surface-subtle p-5 text-center font-mono text-xs text-ink-muted">
              {isFa
                ? "هیچ فایل CSV/TSV در فضای کاری نیست. یک فایل آپلود کنید."
                : "No local CSV/TSV datasets found. Upload a file to begin profiling."}
            </div>
          )}

          {/* Profile Output */}
          {isProfiling && (
            <div className="font-mono text-xs text-primary">
              {isFa ? "در حال پروفایلینگ اسکیما و محاسبه SHA-256..." : "Profiling dataset schema & SHA-256..."}
            </div>
          )}

          {profile && (
            <div className="space-y-2.5 border border-border-subtle bg-surface-subtle p-3.5 font-mono text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2">
                <span dir="ltr" className="break-all font-bold text-primary">
                  {profile.dataset_path}
                </span>
                <span dir="ltr" className="text-[10px] tabular-nums text-ink-muted" title={profile.sha256}>
                  SHA-256: {profile.sha256.slice(0, 16)}…
                </span>
              </div>
              <div className="grid grid-cols-3 gap-2 tabular-nums">
                <div>
                  <span className="block text-[10px] text-ink-muted">{isFa ? "ردیف‌ها" : "ROWS"}</span>
                  <span className="font-semibold text-ink-primary">{profile.row_count}</span>
                </div>
                <div>
                  <span className="block text-[10px] text-ink-muted">{isFa ? "ستون‌ها" : "COLUMNS"}</span>
                  <span className="font-semibold text-ink-primary">{profile.column_count}</span>
                </div>
                <div>
                  <span className="block text-[10px] text-ink-muted">{isFa ? "مقادیر خالی" : "MISSING"}</span>
                  <span dir="ltr" className="font-semibold text-ink-primary">
                    {(profile.missing_cell_ratio * 100).toFixed(2)}%
                  </span>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1 text-[10px]">
                <span className="border border-border-subtle px-2 py-0.5 text-ink-secondary">
                  {isFa ? `عددی: ${profile.numeric_columns.length}` : `Numeric: ${profile.numeric_columns.length}`}
                </span>
                <span className="border border-border-subtle px-2 py-0.5 text-ink-secondary">
                  {isFa
                    ? `دسته‌ای: ${profile.categorical_columns.length}`
                    : `Categorical: ${profile.categorical_columns.length}`}
                </span>
                <span
                  className={`border px-2 py-0.5 ${
                    profile.tabpfn_eligible
                      ? "border-primary/40 text-primary"
                      : "border-accent-warning/40 text-accent-warning"
                  }`}
                >
                  TabPFN v2:{" "}
                  {profile.tabpfn_eligible
                    ? isFa
                      ? "سازگار"
                      : "ELIGIBLE"
                    : isFa
                      ? "خارج از محدوده"
                      : "OUT OF BOUNDS"}
                </span>
              </div>
              {profile.tabpfn_ineligibility_reasons.length > 0 && (
                <div dir="auto" className="text-[10px] text-accent-warning">
                  {profile.tabpfn_ineligibility_reasons.join(" · ")}
                </div>
              )}
            </div>
          )}
        </SurfaceCard>

        {/* Experiment Builder (PolicyGate-Gated) */}
        <SurfaceCard padding="lg" className="min-w-0 space-y-4 border-border-subtle bg-surface lg:col-span-6">
          <div>
            <h3 className="font-mono text-xs font-bold uppercase tracking-wider text-ink-primary">
              {isFa ? "۲. سازنده آزمایش (تحت PolicyGate)" : "2. Experiment Builder (PolicyGate-Gated)"}
            </h3>
            <p className="font-mono text-[10px] text-ink-muted">
              {isFa
                ? "اجرای ایزوله با --network none، ریشه فقط-خواندنی و بودجه ResourceGovernor"
                : "Hardened --network none container bounded by ResourceGovernor"}
            </p>
          </div>

          <form onSubmit={handleRequestExperiment} className="space-y-3 font-mono text-xs">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "مسیر دیتاست" : "DATASET"}
                </label>
                <input
                  type="text"
                  dir="ltr"
                  value={selectedDataset}
                  onChange={(e) => setSelectedDataset(e.target.value)}
                  placeholder="datasets/proactive_feedback.csv"
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary placeholder:text-ink-muted focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "ستون هدف (Target)" : "TARGET COLUMN"}
                </label>
                {profile && profile.columns.length > 0 ? (
                  <select
                    dir="ltr"
                    value={targetColumn}
                    onChange={(e) => setTargetColumn(e.target.value)}
                    className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  >
                    {profile.columns.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    dir="ltr"
                    value={targetColumn}
                    onChange={(e) => setTargetColumn(e.target.value)}
                    placeholder="accepted"
                    className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary placeholder:text-ink-muted focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "موتور اجرا" : "ENGINE MODE"}
                </label>
                <select
                  value={engineMode}
                  onChange={(e) => setEngineMode(e.target.value as AtlasEngineMode)}
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <option value="autogluon_cpu">
                    {isFa ? "AutoGluon CPU (Apache-2.0)" : "AutoGluon CPU (Apache-2.0)"}
                  </option>
                  <option value="tabpfn_fast">
                    {isFa ? "TabPFN v2 Fast (آفلاین · Apache-2.0)" : "TabPFN v2 Fast (Offline · Apache-2.0)"}
                  </option>
                  <option value="autogluon_tabpfn_hybrid">
                    {isFa ? "ترکیبی AutoGluon + TabPFN v2" : "AutoGluon + TabPFN v2 Hybrid"}
                  </option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "نوع مسئله" : "PROBLEM TYPE"}
                </label>
                <select
                  value={problemType}
                  onChange={(e) => setProblemType(e.target.value as TabularProblemType)}
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <option value="auto">{isFa ? "تشخیص خودکار" : "Auto-detect"}</option>
                  <option value="binary">{isFa ? "دودویی (Binary)" : "Binary"}</option>
                  <option value="multiclass">{isFa ? "چندکلاسه (Multiclass)" : "Multiclass"}</option>
                  <option value="regression">{isFa ? "رگرسیون (Regression)" : "Regression"}</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "پروفایل کیفیت" : "PRESET"}
                </label>
                <select
                  value={presets}
                  onChange={(e) => setPresets(e.target.value)}
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <option value="medium_quality">
                    {isFa ? "medium_quality (سریع)" : "medium_quality (fast)"}
                  </option>
                  <option value="good_quality">good_quality</option>
                  <option value="high_quality">high_quality</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3 tabular-nums">
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "سقف زمان (ثانیه)" : "TIME LIMIT (SEC)"}
                </label>
                <input
                  type="number"
                  dir="ltr"
                  min={10}
                  max={1800}
                  value={timeLimit}
                  onChange={(e) => setTimeLimit(Number(e.target.value))}
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-ink-muted">
                  {isFa ? "سقف رم (MiB)" : "MAX RAM CAP (MiB)"}
                </label>
                <input
                  type="number"
                  dir="ltr"
                  min={1024}
                  max={8192}
                  step={512}
                  value={maxRamMib}
                  onChange={(e) => setMaxRamMib(Number(e.target.value))}
                  className="w-full border border-border-strong bg-canvas px-2.5 py-2 text-xs text-ink-primary focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
              </div>
            </div>

            <label className="flex cursor-pointer items-center gap-2 text-[11px] text-ink-secondary">
              <input
                type="checkbox"
                checked={allowGpu}
                disabled={Boolean(statusData?.gpu_lease_locked)}
                onChange={(e) => setAllowGpu(e.target.checked)}
                className="accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              />
              <span>
                {isFa
                  ? "استفاده از GPU (فقط در صورت آزاد بودن قفل AirLLM)"
                  : "Allow GPU acceleration (blocked while AirLLM holds GPU lease)"}
              </span>
            </label>

            {usesTabpfn && (
              <label className="flex cursor-pointer items-start gap-2 border border-accent-warning/40 bg-accent-warning/10 p-2.5 text-[11px] text-accent-warning">
                <input
                  type="checkbox"
                  checked={tabpfnAck}
                  onChange={(e) => setTabpfnAck(e.target.checked)}
                  className="mt-0.5 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
                <span>
                  <AlertTriangle className="me-1 inline h-3.5 w-3.5" />
                  {isFa
                    ? "تایید می‌کنم وزن‌های آفلاین TabPFN v2 تحت مجوز Prior Labs (Apache-2.0 با ذکر منبع) اجرا شوند."
                    : "I acknowledge offline TabPFN v2 weights run under Prior Labs (Apache-2.0 / attribution) terms."}
                </span>
              </label>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-3">
              <span className="text-[10px] text-ink-muted">
                {isFa ? "ریسک: بالا · نیازمند تایید PolicyGate" : "Risk: HIGH · Requires PolicyGate Approval"}
              </span>
              <ActionButton
                type="submit"
                size="sm"
                disabled={isSubmittingExp || !statusData?.sandbox_ready}
              >
                <Play className="h-3.5 w-3.5" />
                {isSubmittingExp
                  ? isFa
                    ? "در حال ارسال به PolicyGate..."
                    : "Submitting..."
                  : isFa
                    ? "درخواست اجرای آزمایش"
                    : "Request Experiment"}
              </ActionButton>
            </div>
          </form>
        </SurfaceCard>
      </div>

      {/* Row 3: Model Arena & Evidence Report */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Experiments List */}
        <SurfaceCard padding="lg" className="min-w-0 space-y-3 border-border-subtle bg-surface lg:col-span-4">
          <h3 className="font-mono text-xs font-bold uppercase tracking-wider text-ink-primary">
            {isFa ? "۳. تاریخچه آزمایش‌ها" : "3. Local Experiments"}
          </h3>
          {experiments.length > 0 ? (
            <DataTable<AtlasExperimentSummary>
              data={experiments}
              columns={experimentColumns}
              getRowId={(experiment) => experiment.experiment_id}
              caption={isFa ? "تاریخچه آزمایش‌های اطلس" : "ATLAS experiment history"}
              pageSize={5}
              maxHeight={320}
              selectable={false}
              locale={isFa ? "fa" : "en"}
              noun={isFa ? ["آزمایش", "آزمایش‌ها"] : ["experiment", "experiments"]}
            />
          ) : (
            <div className="border border-dashed border-border-strong bg-surface-subtle p-6 text-center font-mono text-xs text-ink-muted">
              {isFa ? "هنوز آزمایشی تکمیل نشده است." : "No completed experiments yet."}
            </div>
          )}

          {/* Live atlas.* Event Feed */}
          <div className="border-t border-border-subtle pt-3">
            <div className="mb-1.5 flex items-center gap-1.5 font-mono text-[10px] text-primary">
              <Radio className="h-3 w-3 shrink-0" />
              <span>{isFa ? "جریان زنده رویدادهای اطلس" : "LIVE ATLAS STREAM"}</span>
            </div>
            <div dir="ltr" className="max-h-32 space-y-1 overflow-y-auto border border-border-subtle bg-surface-subtle p-2 font-mono text-[10px] text-ink-secondary">
              {liveAtlasLog.length === 0 ? (
                <span>{isFa ? "در انتظار رویدادهای atlas.*..." : "Waiting for atlas.* events..."}</span>
              ) : (
                liveAtlasLog.map((line, i) => (
                  <div key={i} className="truncate">
                    {line}
                  </div>
                ))
              )}
            </div>
          </div>
        </SurfaceCard>

        {/* Model Arena Leaderboard & Evidence Report */}
        <SurfaceCard padding="lg" className="min-w-0 space-y-4 border-border-subtle bg-surface lg:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <h3 className="font-mono text-xs font-bold uppercase tracking-wider text-ink-primary">
                {isFa ? "۴. میدان مقایسه مدل‌ها و گزارش شواهد" : "4. Model Arena & Evidence Report"}
              </h3>
              <p className="font-mono text-[10px] text-ink-muted">
                {expDetail
                  ? isFa
                    ? `${expDetail.experiment_id} · معیار ارزیابی: ${expDetail.manifest.eval_metric || "--"}`
                    : `${expDetail.experiment_id} · Metric: ${expDetail.manifest.eval_metric || "--"}`
                  : isFa
                    ? "یک آزمایش را برای مشاهده لیدربورد و شواهد انتخاب کنید"
                    : "Select an experiment to inspect leaderboard and provenance"}
              </p>
            </div>
            {expDetail && (
              <ActionButton
                type="button"
                size="sm"
                disabled={isPromoting}
                onClick={() => void handlePromoteSummary()}
              >
                <BookmarkPlus className="h-3.5 w-3.5" />
                {isPromoting
                  ? "..."
                  : isFa
                    ? "ثبت خلاصه در حافظه AZARK"
                    : "Promote Summary to Memory"}
              </ActionButton>
            )}
          </div>

          {expDetail ? (
            <>
              {/* Champion & Provenance Banner */}
              <div className="grid grid-cols-1 gap-3 border border-border-subtle bg-surface-subtle p-3.5 font-mono text-xs sm:grid-cols-3 tabular-nums">
                <div className="min-w-0">
                  <span className="block text-[10px] text-ink-muted">
                    {isFa ? "مدل برتر کاندیدا" : "CANDIDATE CHAMPION"}
                  </span>
                  <span dir="ltr" className="block truncate font-bold text-primary">
                    {expDetail.manifest.best_model || "--"}
                  </span>
                </div>
                <div className="min-w-0">
                  <span className="block text-[10px] text-ink-muted">
                    {isFa
                      ? `امتیاز (${expDetail.manifest.eval_metric || "معیار"})`
                      : `SCORE (${expDetail.manifest.eval_metric || "metric"})`}
                  </span>
                  <span dir="ltr" className="font-bold text-ink-primary">
                    {typeof expDetail.manifest.best_score === "number"
                      ? expDetail.manifest.best_score.toFixed(5)
                      : "--"}
                  </span>
                </div>
                <div className="min-w-0">
                  <span className="block text-[10px] text-ink-muted">
                    {isFa ? "امضای دیتاست (SHA-256)" : "DATASET SHA-256"}
                  </span>
                  <span dir="ltr" className="block truncate text-ink-secondary" title={expDetail.manifest.dataset_sha256}>
                    {(expDetail.manifest.dataset_sha256 || "--").slice(0, 16)}
                  </span>
                </div>
              </div>

              {/* Leaderboard Table */}
              <div className="overflow-x-auto border border-border-subtle bg-surface-subtle">
                <table className="w-full border-collapse text-start font-mono text-xs tabular-nums">
                  <thead>
                    <tr className="border-b border-border-subtle text-start text-[10px] uppercase text-ink-muted">
                      <th className="whitespace-nowrap px-3 py-2 text-start">#</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "مدل" : "Model"}</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "موتور" : "Engine"}</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "امتیاز ارزیابی" : "Score Val"}</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "آموزش (ثانیه)" : "Fit (s)"}</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "پیش‌بینی (ثانیه)" : "Pred (s)"}</th>
                      <th className="whitespace-nowrap px-3 py-2 text-start">{isFa ? "مجوز" : "License"}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle/60">
                    {(expDetail.manifest.leaderboard || []).map((row, idx) => (
                      <tr key={`${row.model_name}-${idx}`} className="hover:bg-surface-elevated">
                        <td className="px-3 py-2 text-ink-muted">{idx + 1}</td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 font-semibold text-ink-primary">
                          {row.model_name}
                        </td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 text-accent-secondary">
                          {row.engine}
                        </td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 font-bold text-primary">
                          {typeof row.score_val === "number" ? row.score_val.toFixed(5) : "--"}
                        </td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 text-ink-secondary">
                          {typeof row.fit_time === "number" ? row.fit_time.toFixed(3) : "--"}
                        </td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 text-ink-secondary">
                          {typeof row.pred_time_val === "number" ? row.pred_time_val.toFixed(4) : "--"}
                        </td>
                        <td dir="ltr" className="whitespace-nowrap px-3 py-2 text-[10px] text-ink-muted">
                          {row.engine === "tabpfn" ? "TabPFN v2 (Apache-2.0)" : "Apache-2.0"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Evidence Provenance Block */}
              <div className="space-y-1 border border-border-subtle bg-surface-subtle p-3 font-mono text-[11px] text-ink-secondary">
                <div className="flex items-center gap-1.5 text-[10px] uppercase text-ink-muted">
                  <Database className="h-3 w-3 shrink-0 text-primary" />
                  <span>{isFa ? "خلاصه شواهد تکرارپذیر" : "Reproducible Evidence Summary"}</span>
                </div>
                <p dir="auto" className="break-words">{expDetail.summary.summary}</p>
                <div dir="ltr" className="break-words text-[10px] text-ink-muted">
                  Artifact: {expDetail.summary.provenance.source_ref} · Completed:{" "}
                  {expDetail.manifest.completed_at || "--"}
                </div>
              </div>
            </>
          ) : (
            <div className="border border-dashed border-border-strong bg-surface-subtle p-10 text-center font-mono text-xs text-ink-muted">
              {isFa
                ? "یک آزمایش از لیست تاریخچه انتخاب کنید یا یک آزمایش جدید اجرا نمایید."
                : "Select a completed experiment on the left or run a new ATLAS experiment."}
            </div>
          )}
        </SurfaceCard>
      </div>
    </div>
  );
}
