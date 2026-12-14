export type AutonomousRunStatus =
  | "QUEUED"
  | "RUNNING"
  | "PAUSED_OWNER"
  | "PAUSED_THERMAL"
  | "PAUSED_POLICY"
  | "COMPLETED"
  | "FAILED"
  | "STOPPED";

export type ThermalState =
  | "NOMINAL"
  | "WARM"
  | "THROTTLED"
  | "CRITICAL_PAUSE"
  | "UNAVAILABLE";

export interface GpuThermalSnapshot {
  temp_c: number | null;
  vram_used_mb: number | null;
  vram_total_mb: number | null;
  utilization_pct: number | null;
  thermal_state: ThermalState;
}

export interface GuardrailConfig {
  gpu_temp_warn_c: number;
  gpu_temp_pause_c: number;
  vram_limit_mb: number;
  auto_rollback_on_test_fail: boolean;
  max_consecutive_rollbacks: number;
  policy_mode: "fail_closed";
}

export interface PendingPolicyGate {
  gate_id: string;
  cycle: number;
  action: string;
  risk_level: "MEDIUM" | "HIGH" | "CRITICAL";
  command_or_path: string;
  expires_at: string;
}

export interface AutonomousRunSnapshot {
  run_id: string;
  status: AutonomousRunStatus;
  origin: "dashboard" | "shell" | "api" | string;
  prompt: string;
  branch: string;
  worktree_path?: string | null;
  base_commit: string;
  head_commit: string;
  started_at: string;
  deadline_at: string;
  elapsed_seconds: number;
  remaining_seconds: number;
  current_cycle: number;
  max_cycles: number;
  rollback_count: number;
  gpu: GpuThermalSnapshot;
  guardrails: GuardrailConfig;
  pending_approval: PendingPolicyGate | null;
  last_error?: string | null;
  event_count: number;
}

export interface AutonomousEventEnvelope {
  seq: number;
  run_id: string;
  event_type: string;
  ts: string;
  payload: Record<string, unknown>;
}

export interface AutonomousCommitInfo {
  commit_hash: string;
  message: string;
  author_date: string;
  files_changed: number;
  insertions: number;
  deletions: number;
}

export interface AutonomousCommitsResponse {
  run_id: string;
  branch: string;
  base_commit: string;
  head_commit: string;
  commits: AutonomousCommitInfo[];
  diff?: string | null;
}

export interface StartAutonomousRunPayload {
  prompt: string;
  duration_minutes: number;
  max_cycles?: number;
  isolation?: {
    base_branch?: string;
    branch_name?: string;
    use_git_worktree?: boolean;
  };
  guardrails?: Partial<GuardrailConfig>;
  origin?: "dashboard" | "shell" | "api";
}


export interface MissionAttemptRecord {
  attempt: number | null;
  status: string;
  elapsed_s: number | null;
  gen_tps: number | null;
  commit_sha?: string | null;
  verification_output?: string;
}

export interface MissionArtifactRecord {
  mission_id: string;
  branch: string;
  target_file: string;
  model_name: string;
  status: string;
  reason: string;
  commit_sha?: string | null;
  total_elapsed_s?: number | null;
  started_at_utc?: string | null;
  finished_at_utc?: string | null;
  attempts: MissionAttemptRecord[];
}

export interface QueueRunResultRecord {
  task_id: string;
  target_file: string;
  model_name: string;
  status: string;
  reason: string;
  commit_sha?: string | null;
}

export interface QueueRunArtifactRecord {
  queue_run_id: string;
  queue_name: string;
  branch: string;
  status: string;
  reason: string;
  total_elapsed_s?: number | null;
  total_tasks: number;
  succeeded_tasks: number;
  failed_tasks: number;
  skipped_tasks: number;
  started_at_utc?: string | null;
  results: QueueRunResultRecord[];
}

export interface BenchmarkStageSummary {
  runs?: number;
  passed?: number;
  pass_rate_pct?: number;
  avg_wall_s?: number;
  avg_tps?: number;
  max_vram_mib?: number;
}

export interface BenchmarkArtifactRecord {
  run_id: string;
  finished_at_utc?: string | null;
  total_elapsed_min?: number | null;
  cycles_completed?: number | null;
  stop_reason?: string;
  hardware_peaks: {
    peak_gpu_temp_c?: number;
    peak_gpu_power_w?: number;
    peak_vram_mib?: number;
    peak_zram_mib?: number;
    telemetry_samples?: number;
  };
  stages: Record<string, BenchmarkStageSummary>;
}

export interface AutonomousArtifactsResponse {
  status: string;
  missions: MissionArtifactRecord[];
  queue_runs: QueueRunArtifactRecord[];
  benchmarks: BenchmarkArtifactRecord[];
}
