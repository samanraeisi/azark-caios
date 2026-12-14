import { bffFetch } from "@/lib/bff/clientFetch";
import { ChatSourceItem } from "@/types/chat";
import { CanonicalTaskLifecycle } from "@/types/overview";

export type { CanonicalTaskLifecycle };

export type OperatorTaskState =
  | "RECEIVED"
  | "OBSERVING"
  | "UNDERSTANDING"
  | "DIAGNOSING"
  | "PAUSED_FOR_APPROVAL"
  | "VERIFYING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "INTERRUPTED";

export interface ValidatedActionStep {
  step_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  rationale: string;
  risk_level: string;
  requires_human_approval: boolean;
}

export interface OperatorTaskRecord {
  task_id: string;
  session_id: string;
  instruction: string;
  engine: string;
  state: OperatorTaskState;
  lifecycle_stage?: CanonicalTaskLifecycle;
  retry_of_task_id?: string | null;
  can_cancel?: boolean;
  can_retry?: boolean;
  require_verification: boolean;
  created_at: string;
  updated_at: string;
  understanding?: {
    retrieval_status?: string;
    model_used?: string;
    synthesis?: string;
    sources?: Array<Record<string, unknown>>;
  } | null;
  validated_plan?: {
    summary?: string;
    root_cause_hypotheses?: string[];
    approved_steps?: ValidatedActionStep[];
    rejected_proposals?: Array<Record<string, unknown>>;
    verification_notes?: string;
  } | null;
  boost_recommendation?: {
    recommended: boolean;
    target_engine?: string;
    reason?: string | null;
    requires_explicit_owner_activation?: boolean;
  };
  boost_report?: {
    analysis_summary?: string;
    findings?: string[];
    recommendations?: string[];
    latency_ms?: number;
  } | null;
  pending_approval_id?: string | null;
  pending_step?: ValidatedActionStep | null;
  verification?: {
    verified: boolean;
    checks_run?: string[];
    evidence?: string[];
    summary?: string;
  } | null;
  step_execution_output?: Record<string, unknown> | null;
  final_response?: string | null;
  error_message?: string | null;
}

export interface OperatorTaskResponse {
  status: string;
  task: OperatorTaskRecord;
}


export async function fetchOperatorTasks(
  limit = 40,
  offset = 0,
  state?: string
): Promise<OperatorTaskRecord[]> {
  const stateQuery = state ? `&state=${encodeURIComponent(state)}` : "";
  const data = await bffFetch<Record<string, unknown>>(
    `/api/operator/tasks?limit=${encodeURIComponent(String(limit))}&offset=${encodeURIComponent(String(offset))}${stateQuery}`,
    { method: "GET" }
  );
  if (Array.isArray(data)) return data as OperatorTaskRecord[];
  if (Array.isArray(data?.tasks)) return data.tasks as OperatorTaskRecord[];
  if (Array.isArray(data?.items)) return data.items as OperatorTaskRecord[];
  return [];
}

export async function submitOperatorTask(
  instruction: string,
  sessionId = "operator-lite-session",
  requireVerification = true
): Promise<OperatorTaskResponse> {
  return bffFetch<OperatorTaskResponse>("/api/operator/tasks", {
    method: "POST",
    body: JSON.stringify({
      instruction,
      session_id: sessionId,
      require_verification: requireVerification,
    }),
  });
}

export async function resumeOperatorTask(taskId: string): Promise<OperatorTaskResponse> {
  return bffFetch<OperatorTaskResponse>(
    `/api/operator/tasks/${encodeURIComponent(taskId)}/resume`,
    {
      method: "POST",
      body: JSON.stringify({}),
    }
  );
}

export async function cancelOperatorTask(
  taskId: string,
  reason = "Cancelled by operator from Command Center"
): Promise<OperatorTaskResponse> {
  return bffFetch<OperatorTaskResponse>(
    `/api/operator/tasks/${encodeURIComponent(taskId)}/cancel`,
    {
      method: "POST",
      body: JSON.stringify({ reason }),
    }
  );
}


export async function retryOperatorTask(taskId: string): Promise<OperatorTaskResponse> {
  return bffFetch<OperatorTaskResponse>(
    `/api/operator/tasks/${encodeURIComponent(taskId)}/retry`,
    {
      method: "POST",
      body: JSON.stringify({}),
    }
  );
}

export async function escalateOperatorTaskBoost(taskId: string): Promise<OperatorTaskResponse> {
  return bffFetch<OperatorTaskResponse>(
    `/api/operator/tasks/${encodeURIComponent(taskId)}/boost`,
    {
      method: "POST",
      body: JSON.stringify({}),
    }
  );
}

export function extractChatSources(task: OperatorTaskRecord): ChatSourceItem[] {
  const rawSources = task.understanding?.sources;
  if (!Array.isArray(rawSources)) return [];
  return rawSources
    .map((item) => ({
      source: String(item.source || item.file || item.path || "local_kb"),
      title: typeof item.title === "string" ? item.title : undefined,
      tier: typeof item.tier === "string" ? item.tier : undefined,
      score: typeof item.score === "number" ? item.score : 0.85,
    }))
    .slice(0, 8);
}

export function formatOperatorTaskText(task: OperatorTaskRecord): string {
  const sections: string[] = [];

  if (task.final_response) {
    sections.push(task.final_response.trim());
  } else if (task.validated_plan?.summary) {
    sections.push(task.validated_plan.summary.trim());
  } else if (task.understanding?.synthesis) {
    sections.push(task.understanding.synthesis.trim());
  } else {
    sections.push(`Task ${task.task_id} transitioned to state: ${task.state}`);
  }

  if (task.state === "PAUSED_FOR_APPROVAL" && task.pending_step) {
    sections.push(
      [
        `[APPROVAL REQUIRED — ${task.pending_step.risk_level.toUpperCase()}]`,
        `Tool: ${task.pending_step.tool_name}`,
        `Rationale: ${task.pending_step.rationale || "Protected workspace mutation"}`,
        `Approval ID: ${task.pending_approval_id || "pending"}`,
      ].join("\n")
    );
  }

  if (task.boost_report?.analysis_summary) {
    sections.push(`[OPERATOR BOOST 27B REPORT]\n${task.boost_report.analysis_summary}`);
  } else if (task.boost_recommendation?.recommended) {
    sections.push(
      `[BOOST ADVISORY]: ${task.boost_recommendation.reason || "Complex reasoning detected. Manual 27B Boost escalation available."}`
    );
  }

  if (task.verification?.summary) {
    const tag = task.verification.verified ? "VERIFIED" : "UNVERIFIED";
    sections.push(`[${tag}]: ${task.verification.summary}`);
  }

  if (task.error_message) {
    sections.push(`[RUNTIME ERROR]: ${task.error_message}`);
  }

  return sections.join("\n\n");
}
export interface AtlasReflexStatus {
  engine_mode: "cold_start_system1" | "atlas_reflex_sklearn" | "atlas_reflex_tabpfn" | string;
  tabpfn_installed: boolean;
  dataset_path: string;
  labeled_rows: number;
  accepted_count: number;
  dismissed_count: number;
  min_rows_for_ml: number;
  preference_rules: string[];
}

export interface ProactiveScenarioCard {
  id: string;
  badge: string;
  badge_tone: string;
  card_type: "fix" | "watch" | "todo" | "resurface" | string;
  card_source: string;
  route: string;
  title_fa: string;
  title_en: string;
  reason_fa: string;
  reason_en: string;
  prompt_fa: string;
  prompt_en: string;
  score: number;
  system1_prob?: number | null;
  atlas_prob?: number | null;
  evidence?: Record<string, unknown>;
  features: Record<string, unknown>;
}

export interface ProactiveCycleResponse {
  generated_at: string;
  state_hash: string;
  cycle_index: number;
  recommended_poll_seconds: number;
  silence_gate_active: boolean;
  working_state_fa: string;
  working_state_en: string;
  platform_id: string;
  os_name: string;
  window_capture: string;
  active_window_title?: string | null;
  active_app_groups: string[];
  total_candidates: number;
  atlas_reflex: AtlasReflexStatus;
  scenarios: ProactiveScenarioCard[];
}

export interface ScenarioFeedbackResponse {
  recorded: boolean;
  scenario_id: string;
  accepted: boolean;
  labeled_rows: number;
  atlas_reflex: AtlasReflexStatus;
}

export async function fetchProactiveScenarios(opts?: {
  limit?: number;
  exclude?: string[];
  useSystemOne?: boolean;
}): Promise<ProactiveCycleResponse> {
  const qs = new URLSearchParams({
    limit: String(opts?.limit ?? 4),
    use_system_one: opts?.useSystemOne ? "true" : "false",
  });
  if (opts?.exclude && opts.exclude.length > 0) {
    qs.set("exclude", opts.exclude.join(","));
  }
  return bffFetch<ProactiveCycleResponse>(`/api/operator/scenarios?${qs.toString()}`);
}

export async function sendProactiveScenarioFeedback(
  card: ProactiveScenarioCard,
  accepted: boolean
): Promise<ScenarioFeedbackResponse> {
  return bffFetch<ScenarioFeedbackResponse>("/api/operator/scenarios/feedback", {
    method: "POST",
    body: JSON.stringify({
      scenario_id: card.id,
      accepted,
      card_source: card.card_source,
      card_type: card.card_type,
      route_tier: card.route,
      system1_prob: card.system1_prob ?? card.score,
      features: card.features,
    }),
  });
}
