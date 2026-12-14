import type { McpOverviewTelemetry, ShellOverviewTelemetry } from "./shell";
import { NetworkAuditEvent, NetworkProfileType } from "./security";

export type DataState = "real" | "degraded" | "unavailable" | "simulated";

export type CanonicalTaskLifecycle =
  | "queued"
  | "planning"
  | "running"
  | "waiting_for_approval"
  | "completed"
  | "failed"
  | "cancelled";

export interface GpuHardwareMetrics {
  available: boolean;
  name: string;
  pstate: string;
  temp_c: number | null;
  power_w: number | null;
  power_limit_w: number | null;
  util_percent: number | null;
  vram_used_mb: number;
  vram_total_mb: number;
  vram_percent: number;
  core_clock_mhz: number | null;
  mem_clock_mhz: number | null;
  power_healthy: boolean;
  sw_power_cap_active: boolean;
  health_reason: string;
}

export interface GpuArbiterLockState {
  locked: boolean;
  owner?: string | null;
  engine?: string | null;
  pid?: number | null;
  timestamp_utc?: string | null;
}

export interface OllamaLoadedModelInfo {
  name: string;
  size_vram_mb: number;
  size_mb: number;
  expires_at?: string | null;
}

export interface OllamaInstalledModelInfo {
  name: string;
  size_gb: number;
  parameter_size?: string;
  quantization?: string;
  family?: string;
}

export interface OllamaRuntimeSnapshot {
  online: boolean;
  loaded: OllamaLoadedModelInfo[];
  installed: OllamaInstalledModelInfo[];
}

export interface RahcCalibrationSnapshot {
  generated_at_utc?: string;
  engine_used?: string;
  engine_note?: string;
  thermal_p95_c?: number;
  recommended_thermal_guard_c?: number;
  p_fail_map?: Record<string, number>;
  d3_airllm_27b?: {
    tested: boolean;
    delta_time_d3_sec: number;
    measured_tps: number;
    peak_zram_mib: number;
    max_invocations_per_6h: number;
    min_free_vram_mib: number;
    max_start_temp_c: number;
    timeout_sec: number;
  };
}

export interface HardwareMetrics {
  data_state?: DataState;
  error?: string;
  cpu_percent?: number;
  cpu_cores?: number;
  ram_used_mb?: number;
  ram_total_mb?: number;
  ram_percent?: number;
  disk_used_gb?: number;
  disk_total_gb?: number;
  disk_percent?: number;
  zram_used_mb?: number;
  zram_total_mb?: number;
  gpu?: GpuHardwareMetrics;
  uptime_seconds: number;
}

export interface AirLLMQueueTelemetry {
  active_jobs: number;
  waiting_jobs: number;
  max_queue_size: number;
  warm_worker_active: boolean;
}

export interface AirLLMReadinessTelemetry extends AirLLMQueueTelemetry {
  data_state: DataState;
  status: "healthy" | "degraded" | "unhealthy" | "unavailable" | "error" | string;
  engine: string;
  runtime_python_exists?: boolean;
  fast_model_path_exists?: boolean;
  deep_model_path_exists?: boolean;
  idle_ttl_seconds?: number;
  error?: string;
}

export interface RegisteredAgentInfo {
  agent_id: string;
  name: string;
  role: string;
  domain: string;
  capabilities: string[];
  tools?: string[];
  risk_level?: string;
  health: string;
  default_tier?: string;
  skill_tier?: string;
  source_pattern?: string;
}

export interface SkillModuleInfo {
  name: string;
  description: string;
  tiers: string[];
  domains: string[];
  priority: number;
  estimated_tokens: number;
  max_tokens: number;
  source: string;
  triggers_count: number;
}

export interface SkillsOverviewTelemetry {
  data_state: DataState;
  count: number;
  by_tier: Record<string, number>;
  items: SkillModuleInfo[];
  error?: string;
}

export interface PendingApprovalItem {
  request_id: string;
  task_id?: string;
  session_id?: string;
  tool_name: string;
  tool_arguments?: Record<string, unknown>;
  reason?: string;
  risk_level: string;
  action_fingerprint: string;
  requested_at?: string;
  expires_at?: string;
}

export interface OverviewTaskSummary {
  task_id: string;
  session_id: string;
  instruction: string;
  engine: string;
  state: string;
  lifecycle_stage?: CanonicalTaskLifecycle;
  retry_of_task_id?: string | null;
  can_cancel?: boolean;
  can_retry?: boolean;
  pending_approval_id?: string | null;
  created_at: string;
  updated_at: string;
  final_response?: string | null;
  error_message?: string | null;
}

export interface OverviewTaskError {
  task_id: string;
  state: string;
  lifecycle_stage?: CanonicalTaskLifecycle | string;
  error_message: string;
  updated_at: string;
}

export interface IsolatedNexusAdapterInfo {
  adapter_id: string;
  repo_slug: string;
  domain: string;
  status: "READY" | "DEGRADED" | "UNAVAILABLE" | string;
  execution_mode: string;
  requires_policy_gate: boolean;
  details: string;
  checked_at?: string;
}

export interface AtlasOverviewTelemetry {
  data_state: DataState;
  sandbox_image: string;
  sandbox_ready: boolean;
  sandbox_image_id?: string | null;
  sandbox_error?: string | null;
  datasets_count: number;
  experiments_count: number;
  ram_available_mib: number;
  vram_free_mib: number;
  gpu_lease_locked: boolean;
  cpu_budget_allowed: boolean;
  cpu_budget_reason: string;
  recommended_cpu_threads: number;
}

export interface OverviewTelemetryResponse {
  timestamp: string;
  status: string;
  runtime: string;
  data_states?: {
    overall: DataState;
    ai_core: DataState;
    hardware: DataState;
    tasks: DataState;
    approvals: DataState;
    security: DataState;
  };
  ai_core: {
    state: "IDLE" | "ACTIVE_STREAM" | "RUNNING" | "EXECUTING" | "WAITING_APPROVAL" | string;
    inference_policy?: string;
    fast_model: string;
    coder_fast_model?: string;
    coder_core_model?: string;
    deep_model: string;
    gpu_arbiter?: GpuArbiterLockState;
    ollama_runtime?: OllamaRuntimeSnapshot;
    rahc_calibration?: RahcCalibrationSnapshot | null;
    readiness?: AirLLMReadinessTelemetry;
    queue?: AirLLMQueueTelemetry;
    active_ws_clients: number;
    active_components: string[];
  };
  hardware: HardwareMetrics;
  tasks?: {
    data_state: DataState;
    active_count: number;
    active: OverviewTaskSummary[];
    recent_errors_count: number;
    recent_errors: OverviewTaskError[];
    recent_total: number;
  };
  agents: RegisteredAgentInfo[];
  skills?: SkillsOverviewTelemetry;
  tools: string[];
  adapters?: IsolatedNexusAdapterInfo[];
  atlas?: AtlasOverviewTelemetry;
  shell?: ShellOverviewTelemetry;
  mcp?: McpOverviewTelemetry;
  approvals: {
    data_state?: DataState;
    pending_count: number;
    requests: PendingApprovalItem[];
  };
  security: {
    data_state?: DataState;
    effective_profile: NetworkProfileType;
    default_profile: NetworkProfileType;
    owner_override: NetworkProfileType | null;
    archive_db_connected: boolean;
    recent_events_count: number;
    recent_events: NetworkAuditEvent[];
  };
}
