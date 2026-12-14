import { bffFetch } from "@/lib/bff/clientFetch";

export interface SkillSummary {
  name: string;
  description: string;
  tiers: string[];
  domains: string[];
  triggers: string[];
  priority: number;
  max_tokens: number;
  estimated_tokens: number;
  source: string;
  body?: string;
  matched_triggers?: string[];
  match_reason?: "keyword_trigger" | "baseline_priority";
}

export interface SkillsCatalogResponse {
  status: string;
  data_state: string;
  total: number;
  by_tier: Record<string, number>;
  skills: SkillSummary[];
}

export interface SkillMatchResponse {
  status: string;
  data_state: string;
  query: string;
  tier: string;
  matched_count: number;
  total_estimated_tokens: number;
  matched_skills: SkillSummary[];
  rendered_preview: string;
}

export interface RegisteredMcpServer {
  server_id: string;
  transport: string;
  enabled: boolean;
  read_only: boolean;
  allowed_tools_count: number;
  bridged_on_http_mcp: boolean;
  bridged_prefix: string | null;
  declarative: boolean;
  source_repo: string | null;
}

export interface McpToolSchema {
  name: string;
  title?: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
}

export interface McpServerToolsResponse {
  status: "online" | "unavailable" | "disabled";
  data_state: string;
  server_id: string;
  read_only: boolean;
  transport: string;
  latency_ms: number;
  tools_count: number;
  tools: McpToolSchema[];
  error?: string;
}

export async function fetchSkillsCatalog(): Promise<SkillsCatalogResponse> {
  return bffFetch<SkillsCatalogResponse>("/api/skills", { method: "GET" });
}

export async function fetchSkillDetail(name: string): Promise<SkillSummary> {
  const res = await bffFetch<{ skill: SkillSummary }>(`/api/skills/${encodeURIComponent(name)}`, {
    method: "GET",
  });
  return res.skill;
}

export async function matchSkillsPrompt(
  query: string,
  tier: "tiny" | "fast" | "deep" | "agent" = "agent"
): Promise<SkillMatchResponse> {
  return bffFetch<SkillMatchResponse>("/api/skills/match", {
    method: "POST",
    body: JSON.stringify({ query, tier, max_skills: 3 }),
  });
}

export async function reloadSkillsCatalog(): Promise<{ total: number; skill_names: string[] }> {
  return bffFetch<{ total: number; skill_names: string[] }>("/api/skills/reload", {
    method: "POST",
  });
}

export async function fetchMcpServers(): Promise<{ servers: RegisteredMcpServer[]; total: number }> {
  return bffFetch<{ servers: RegisteredMcpServer[]; total: number }>("/api/mcp/servers", {
    method: "GET",
  });
}

export async function probeMcpServerTools(serverId: string): Promise<McpServerToolsResponse> {
  return bffFetch<McpServerToolsResponse>(
    `/api/mcp/servers/${encodeURIComponent(serverId)}/tools`,
    { method: "GET" }
  );
}

export async function reloadMcpServers(): Promise<{ status: string; total_servers: number }> {
  return bffFetch<{ status: string; total_servers: number }>("/api/mcp/servers/reload", {
    method: "POST",
  });
}
