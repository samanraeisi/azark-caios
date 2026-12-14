import type { DataState } from "./overview";

export interface ShellOverviewTelemetry {
  data_state: DataState;
  image: string;
  image_ready: boolean;
  active_sessions: number;
  total_sessions: number;
  max_sessions: number;
  mcp_bridge_enabled: boolean;
  default_model: string;
}

export interface McpServerSummary {
  server_id: string;
  transport: string;
  enabled: boolean;
  read_only: boolean;
  allowed_tools_count: number;
  wildcard_tools?: boolean;
  repo_allowlist: string[];
  pinned_version: string;
  source_repo: string;
}

export interface McpOverviewTelemetry {
  data_state: DataState;
  total_servers: number;
  enabled_servers: number;
  servers: McpServerSummary[];
}

export interface ShellStatusResponse {
  status: string;
  shell: ShellOverviewTelemetry;
  mcp_servers?: McpOverviewTelemetry;
  default_workspace: string;
  models: string[];
}

export interface ShellSessionInfo {
  session_id: string;
  project_dir: string;
  model_id: string;
  created_by: string;
  cols: number;
  rows: number;
  pid: number | null;
  status: "RUNNING" | "EXITED" | "TERMINATED" | string;
  exit_code: number | null;
  attached_clients: number;
  bytes_in: number;
  bytes_out: number;
  created_at: string;
  last_activity_at: string;
}

export interface CreateShellSessionPayload {
  project_dir?: string;
  model_id?: string;
  cols?: number;
  rows?: number;
}

export interface ShellWsHandshakeResponse {
  wsUrl: string;
  sessionId: string;
}
