export interface CodebaseGraphNode {
  id: number;
  label: string;
  name: string;
  qualified_name: string;
  file_path: string;
  start_line: number;
  end_line: number;
  degree: number;
}

export interface CodebaseGraphEdge {
  id: number;
  source: number;
  target: number;
  type: string;
}

export interface CodebaseGraphStats {
  total_nodes: number;
  total_edges: number;
  returned_nodes: number;
  returned_edges: number;
  label_counts: Record<string, number>;
  edge_type_counts: Record<string, number>;
}

export interface CodebaseGraphResponse {
  db_available: boolean;
  project: string;
  indexed_at: string | null;
  root_path: string;
  mode: "architecture" | "full" | "local";
  stats: CodebaseGraphStats;
  nodes: CodebaseGraphNode[];
  edges: CodebaseGraphEdge[];
}

export interface CodebaseSnippetResponse {
  file_path: string;
  total_lines: number;
  start_line: number;
  end_line: number;
  truncated: boolean;
  editable: boolean;
  content: string;
}

export async function fetchCodebaseGraph(params: {
  mode?: "architecture" | "full";
  labels?: string[];
  search?: string;
  focusId?: number | null;
  hops?: 1 | 2;
  maxNodes?: number;
  maxEdges?: number;
  signal?: AbortSignal;
}): Promise<CodebaseGraphResponse> {
  const qs = new URLSearchParams();
  if (params.mode) qs.set("mode", params.mode);
  if (params.labels && params.labels.length > 0) qs.set("labels", params.labels.join(","));
  if (params.search && params.search.trim()) qs.set("search", params.search.trim());
  if (params.focusId) {
    qs.set("focus_id", String(params.focusId));
    qs.set("hops", String(params.hops ?? 1));
  }
  if (params.maxNodes) qs.set("max_nodes", String(params.maxNodes));
  if (params.maxEdges) qs.set("max_edges", String(params.maxEdges));

  const res = await fetch(`/api/codebase/graph?${qs.toString()}`, {
    method: "GET",
    cache: "no-store",
    signal: params.signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Graph request failed (${res.status})`);
  }
  return data as CodebaseGraphResponse;
}

export async function fetchCodebaseSnippet(params: {
  filePath: string;
  startLine?: number;
  endLine?: number;
  fullFile?: boolean;
  signal?: AbortSignal;
}): Promise<CodebaseSnippetResponse> {
  const qs = new URLSearchParams({ file_path: params.filePath });
  if (params.startLine) qs.set("start_line", String(params.startLine));
  if (params.endLine) qs.set("end_line", String(params.endLine));
  if (params.fullFile) qs.set("full_file", "true");

  const res = await fetch(`/api/codebase/snippet?${qs.toString()}`, {
    method: "GET",
    cache: "no-store",
    signal: params.signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Snippet request failed (${res.status})`);
  }
  return data as CodebaseSnippetResponse;
}

export async function saveCodebaseFileEdit(payload: {
  file_path: string;
  content: string;
}): Promise<{ status: string; file_path: string; bytes_written: number; total_lines: number }> {
  const res = await fetch("/api/codebase/edit", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-AZARK-Requested-With": "AzarkStudioBFF" },
    body: JSON.stringify(payload),
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Save failed (${res.status})`);
  }
  return data;
}

export async function triggerCodebaseReindex(mode: "incremental" | "full" = "incremental") {
  const res = await fetch("/api/codebase/reindex", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-AZARK-Requested-With": "AzarkStudioBFF" },
    body: JSON.stringify({ mode }),
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Re-index failed (${res.status})`);
  }
  return data;
}
