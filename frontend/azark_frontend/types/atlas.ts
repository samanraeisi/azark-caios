import { DataState } from "./overview";
import { OperatorTaskRecord } from "@/services/operatorApi";

export type AtlasEngineMode = "autogluon_cpu" | "autogluon_tabpfn_hybrid" | "tabpfn_fast";
export type TabularProblemType = "auto" | "binary" | "multiclass" | "regression";

export interface AtlasModelAdapterInfo {
  adapter_id: AtlasEngineMode | string;
  name: string;
  families: string[];
  license_id: string;
  commercial_status: string;
  hardware_mode: string;
  offline_ready: boolean;
  default_enabled: boolean;
  limits?: {
    max_rows: number;
    max_features: number;
    max_classes: number;
  };
  notes: string;
}

export interface AtlasStatusResponse {
  status: string;
  timestamp: string;
  data_state: DataState;
  sandbox_image: string;
  sandbox_ready: boolean;
  sandbox_image_id: string | null;
  sandbox_error: string | null;
  tabpfn_in_image?: boolean;
  tabpfn_weights_cached?: boolean;
  tabpfn_classifier_cached?: boolean;
  tabpfn_regressor_cached?: boolean;
  tabpfn_sandbox_ready?: boolean;
  reflex_status?: {
    engine_mode: string;
    tabpfn_installed: boolean;
    tabpfn_weights_cached?: boolean;
    dataset_path: string;
    labeled_rows: number;
    accepted_count: number;
    dismissed_count: number;
    min_rows_for_ml: number;
    preference_rules: string[];
  } | null;
  datasets_count: number;
  experiments_count: number;
  ram_available_mib: number;
  vram_free_mib: number;
  gpu_lease_locked: boolean;
  cpu_budget_allowed: boolean;
  cpu_budget_reason: string;
  recommended_cpu_threads: number;
  models: AtlasModelAdapterInfo[];
}

export interface AtlasDatasetItem {
  dataset_path: string;
  filename: string;
  format: string;
  file_size_bytes: number;
  modified_at: string;
}

export interface TabularDatasetProfile {
  dataset_path: string;
  sha256: string;
  file_size_bytes: number;
  row_count: number;
  column_count: number;
  columns: string[];
  numeric_columns: string[];
  categorical_columns: string[];
  missing_cell_ratio: number;
  target_column: string | null;
  target_unique_count: number | null;
  inferred_problem_type: TabularProblemType;
  tabpfn_eligible: boolean;
  tabpfn_ineligibility_reasons: string[];
}

export interface ModelLeaderboardEntry {
  model_name: string;
  engine: string;
  score_val: number | null;
  pred_time_val: number | null;
  fit_time: number | null;
  stack_level: number | null;
}

export interface AtlasExperimentSummary {
  experiment_id: string;
  status: string;
  engine_mode: string;
  dataset_path: string;
  dataset_sha256?: string | null;
  target_column: string;
  problem_type?: string | null;
  eval_metric?: string | null;
  best_model?: string | null;
  best_score?: number | null;
  models_evaluated: number;
  completed_at?: string | null;
  manifest_path?: string | null;
}

export interface AtlasExperimentManifest {
  experiment_id: string;
  engine_mode: string;
  dataset_path: string;
  dataset_sha256?: string;
  target_column: string;
  problem_type?: string | null;
  eval_metric?: string | null;
  best_model?: string | null;
  best_score?: number | null;
  leaderboard: ModelLeaderboardEntry[];
  completed_at?: string;
}

export interface AtlasExperimentDetailResponse {
  status: string;
  experiment_id: string;
  summary: {
    experiment_id: string;
    summary: string;
    best_model: string | null;
    best_score: number | null;
    eval_metric: string | null;
    top_models: ModelLeaderboardEntry[];
    provenance: {
      source_type: string;
      source_ref: string;
      dataset_sha256?: string;
      completed_at?: string;
    };
  };
  manifest: AtlasExperimentManifest;
  spec: Record<string, unknown>;
}

export interface AtlasExperimentRequestPayload {
  dataset_path: string;
  target_column: string;
  experiment_id?: string;
  problem_type: TabularProblemType;
  presets: string;
  time_limit_seconds: number;
  engine_mode: AtlasEngineMode;
  max_ram_mib: number;
  allow_gpu: boolean;
  tabpfn_license_acknowledged: boolean;
}

export interface AtlasExperimentRequestResponse {
  status: string;
  experiment_id: string;
  task: OperatorTaskRecord;
  pending_approval_id: string | null;
  dataset_profile: TabularDatasetProfile;
}
