import { bffFetch } from "@/lib/bff/clientFetch";

export type DistillationDomain = "persian_chat" | "tool_json" | "code_debug";

export interface DistillationTrace {
  trace_id?: string;
  id?: string;
  domain?: DistillationDomain | string;
  accepted?: boolean;
  score?: number;
  teacher_model?: string;
  student_model?: string;
  prompt?: string;
  response?: string;
  rejection_reason?: string | null;
  created_at?: string;
  timestamp?: string;
}

export interface DistillationDomainStats {
  domain: DistillationDomain | string;
  total: number;
  accepted: number;
  rejected: number;
}

export interface DistillationStatus {
  teacher_model: string;
  student_model: string;
  total_traces: number;
  accepted_traces: number;
  rejected_traces: number;
  by_domain?: DistillationDomainStats[];
  domains?: Record<string, { total?: number; accepted?: number; rejected?: number }>;
  last_harvest_at?: string | null;
  last_export_at?: string | null;
  export_path?: string | null;
  thermal_guard_c?: number;
}

export interface DistillationHarvestRequest {
  domain: DistillationDomain;
  count: number;
}

export interface DistillationHarvestResult {
  status?: string;
  domain?: DistillationDomain | string;
  requested?: number;
  harvested?: number;
  accepted?: number;
  rejected?: number;
  traces?: DistillationTrace[];
  message?: string;
}

export interface DistillationExportResult {
  status?: string;
  path?: string;
  export_path?: string;
  exported_count?: number;
  format?: string;
  message?: string;
}

export type DistillationEvalSuite = "persian_chat" | "tool_json" | "security_guard";

export interface DistillationTrainingMetrics {
  status?: string;
  train_loss?: number | null;
  steps?: number;
  peak_vram_mb?: number;
  elapsed_sec?: number;
  [key: string]: unknown;
}

export interface EmployeeRoleDefinition {
  default_tag: string;
  domains: string[];
}

export type EmployeeRolesCatalog = Record<string, EmployeeRoleDefinition>;

export interface DistillationTrainingRun {
  run_id?: string;
  id?: string;
  status?: string;
  dataset_path?: string;
  base_model_path?: string;
  ollama_base_model?: string;
  student_tag?: string | null;
  employee_role?: string | null;
  domain?: string;
  output_dir?: string;
  output_tag?: string;
  output_model?: string;
  epochs?: number;
  lora_r?: number;
  max_seq_len?: number;
  dry_run?: boolean;
  loss?: number;
  final_loss?: number;
  train_loss?: number;
  peak_vram_mb?: number;
  peak_vram?: number;
  metrics?: DistillationTrainingMetrics | null;
  process_id?: number;
  created_at?: string;
  started_at?: string;
  completed_at?: string;
  finished_at?: string;
  error?: string | null;
  message?: string;
}

export interface StudentTrainingRequest {
  base_model_path: string;
  ollama_base_model: string;
  student_tag: string;
  employee_role?: string;
  domain?: string;
  epochs: number;
  lora_r: number;
  max_seq_len: number;
  dry_run: boolean;
}

export interface TrainingRunsResponse {
  status?: string;
  runs?: DistillationTrainingRun[];
  items?: DistillationTrainingRun[];
  active_student?: string | null;
  baseline_model?: string | null;
  available_base_models?: unknown;
  employee_roles?: EmployeeRolesCatalog;
}

export interface StudentTrainingResult extends DistillationTrainingRun {
  status?: string;
  message?: string;
}

export interface StudentEvaluationRequest {
  candidate_model: string;
  baseline_model: string;
  sample_limit: number;
}

export interface DistillationSuiteScore {
  suite: DistillationEvalSuite | string;
  candidate?: number;
  baseline?: number;
  delta?: number;
  candidate_score?: number;
  baseline_score?: number;
  passed?: boolean;
}

export interface DistillationEvaluationResult {
  eval_id?: string;
  id?: string;
  status?: string;
  candidate_model?: string;
  baseline_model?: string;
  sample_limit?: number;
  passed_gate?: boolean;
  gate_passed?: boolean;
  suites?: DistillationSuiteScore[] | Record<string, Omit<DistillationSuiteScore, "suite">>;
  suite_scores?: DistillationSuiteScore[] | Record<string, Omit<DistillationSuiteScore, "suite">>;
  created_at?: string;
  message?: string;
}

export interface PromoteStudentRequest {
  eval_id: string;
  owner_approved: boolean;
}

export interface DistillationPromotionResult {
  status?: string;
  promoted?: boolean;
  eval_id?: string;
  student_model?: string;
  previous_model?: string;
  message?: string;
}

export interface DistillationRollbackResult {
  status?: string;
  rolled_back?: boolean;
  student_model?: string;
  baseline_model?: string;
  message?: string;
}

export async function fetchDistillationStatus(): Promise<DistillationStatus> {
  return bffFetch<DistillationStatus>("/api/distillation/status", { method: "GET" });
}

export async function fetchDistillationTraces(params?: {
  limit?: number;
  acceptedOnly?: boolean;
}): Promise<DistillationTrace[]> {
  const q = new URLSearchParams();
  if (typeof params?.limit === "number") q.set("limit", String(params.limit));
  if (typeof params?.acceptedOnly === "boolean") q.set("accepted_only", String(params.acceptedOnly));
  const res = await bffFetch<{ traces?: DistillationTrace[] } | DistillationTrace[]>(
    `/api/distillation/traces${q.toString() ? `?${q.toString()}` : ""}`,
    { method: "GET" }
  );
  return Array.isArray(res) ? res : Array.isArray(res?.traces) ? res.traces : [];
}

export async function harvestDistillationBatch(
  payload: DistillationHarvestRequest
): Promise<DistillationHarvestResult> {
  return bffFetch<DistillationHarvestResult>("/api/distillation/harvest", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function exportDistillationDataset(payload?: {
  acceptedOnly?: boolean;
  format?: "chatml_jsonl";
}): Promise<DistillationExportResult> {
  return bffFetch<DistillationExportResult>("/api/distillation/export", {
    method: "POST",
    body: JSON.stringify(payload ?? { accepted_only: true, format: "chatml_jsonl" }),
  });
}

export async function getTrainingRunsResponse(): Promise<TrainingRunsResponse> {
  const res = await bffFetch<
    TrainingRunsResponse | DistillationTrainingRun[]
  >("/api/distillation/training/runs", { method: "GET" });
  if (Array.isArray(res)) return { runs: res };
  return res ?? {};
}

export async function getTrainingRuns(): Promise<DistillationTrainingRun[]> {
  const res = await getTrainingRunsResponse();
  return Array.isArray(res.runs) ? res.runs : Array.isArray(res.items) ? res.items : [];
}

export async function startStudentTraining(
  payload: StudentTrainingRequest
): Promise<StudentTrainingResult> {
  return bffFetch<StudentTrainingResult>("/api/distillation/training/start", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function runStudentEvaluation(
  payload: StudentEvaluationRequest
): Promise<DistillationEvaluationResult> {
  return bffFetch<DistillationEvaluationResult>("/api/distillation/eval/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getEvaluationHistory(limit?: number): Promise<DistillationEvaluationResult[]> {
  const q = new URLSearchParams();
  if (typeof limit === "number") q.set("limit", String(limit));
  const res = await bffFetch<
    { history?: DistillationEvaluationResult[]; items?: DistillationEvaluationResult[] } | DistillationEvaluationResult[]
  >(`/api/distillation/eval/history${q.toString() ? `?${q.toString()}` : ""}`, { method: "GET" });
  if (Array.isArray(res)) return res;
  return Array.isArray(res?.history)
    ? res.history
    : Array.isArray(res?.items)
      ? res.items
      : [];
}

export async function promoteStudentModel(
  payload: PromoteStudentRequest
): Promise<DistillationPromotionResult> {
  return bffFetch<DistillationPromotionResult>("/api/distillation/promote", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function rollbackStudentModel(): Promise<DistillationRollbackResult> {
  return bffFetch<DistillationRollbackResult>("/api/distillation/rollback", {
    method: "POST",
    body: JSON.stringify({}),
  });
}
