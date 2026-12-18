/**
 * Client helpers for the 1-Click Frontend Redesign Studio.
 *
 * All network calls go through ``bffFetch`` so a 401 from any protected
 * redesign BFF route automatically triggers the calm session-expired flow.
 * Normalizers are defensive: backend payload shapes (snake_case/camelCase,
 * nested review packets) degrade to clean unavailable states instead of
 * throwing in the UI.
 */

import { bffFetch } from "@/lib/bff/clientFetch";

export type RedesignStageStatus = "complete" | "active" | "pending";
export type RedesignTimelineStatus = RedesignStageStatus | "event";

export interface RedesignSkillReadiness {
  name: string;
  phase: string;
  conflictGroup: string;
}

export interface NormalizedRedesignCatalog {
  designMdPresent: boolean;
  agentsMdPresent: boolean;
  skills: RedesignSkillReadiness[];
  maxActiveSkills: number;
  mcpReady: boolean;
  mcpTools: string[];
  ready: boolean;
  hasError: boolean;
}

export interface RedesignEvent {
  /** Canonical stage type when recognized, otherwise the raw emitted type. */
  type: string;
  /** Index into REDESIGN_STAGES, or -1 for unrecognized events. */
  stageIndex: number;
  label: string;
  message: string;
  timestamp: string | null;
}

export interface RedesignTimelineStage {
  type: string;
  label: string;
  status: RedesignTimelineStatus;
}

export interface RedesignPreview {
  before: string | null;
  after: string | null;
  summary: string | null;
  beforeArtifactId: string | null;
  afterArtifactId: string | null;
  beforeImageUrl: string | null;
  afterImageUrl: string | null;
  captureMode: string | null;
}

export interface RedesignDiffStats {
  files: number;
  insertions: number;
  deletions: number;
}

export interface NormalizedRedesignRun {
  runId: string;
  status: string;
  targetSlice: string | null;
  branch: string | null;
  diffHash: string | null;
  wcagViolations: number | null;
  propsContractLocked: boolean | null;
  iterationsUsed: number | null;
  iterationsMax: number;
  preview: RedesignPreview | null;
  mode: "dry_run" | "live_edit";
  modelUsed: string | null;
  changedFiles: string[];
  diffPreview: string | null;
  diffStats: RedesignDiffStats | null;
  toolParams: unknown;
  dryRun: boolean;
  isolatedWorktree: boolean;
  events: RedesignEvent[];
  error: string | null;
  failureReason: string | null;
  modelProfile: ModelProfile;
  previewServer: NormalizedPreviewServer;
  applyResult: NormalizedApplyResult | null;
}

export type ModelProfile = "auto" | "fast" | "deep";

export interface NormalizedPreviewServer {
  active: boolean;
  url: string | null;
  port: number | null;
  status: string;
}

export interface NormalizedApplyResult {
  applied: boolean;
  mergeCommit: string | null;
  rebuilt: boolean;
  restarted: boolean;
  detail: string | null;
}

export const REDESIGN_STAGES = [
  { type: "RUN_STARTED", label: "Run started" },
  { type: "STEP_STARTED", label: "Step started" },
  { type: "TOOL_CALL_START", label: "Tool call started" },
  { type: "TOOL_CALL_RESULT", label: "Tool result" },
  { type: "STATE_DELTA", label: "State updated" },
  { type: "PREVIEW_READY", label: "Preview ready" },
  { type: "HITL_REVIEW_READY", label: "Review ready" },
  { type: "RUN_COMPLETED", label: "Run completed" },
] as const;

const STAGE_INDEX: Record<string, number> = Object.fromEntries(
  REDESIGN_STAGES.map((stage, index) => [stage.type, index])
);

const STAGE_ALIASES: Record<string, string> = {
  COMPLETED: "RUN_COMPLETED",
  RUN_FINISHED: "RUN_COMPLETED",
  FINISHED: "RUN_COMPLETED",
  REVIEW_READY: "HITL_REVIEW_READY",
  PHASE_STARTED: "STEP_STARTED",
  TOOL_RESULT: "TOOL_CALL_RESULT",
};

type JsonRecord = Record<string, unknown>;

function isRecord(value: unknown): value is JsonRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function firstText(record: JsonRecord, keys: string[]): string | null {
  for (const key of keys) {
    const value = text(record[key]);
    if (value) return value;
  }
  return null;
}

function boolFrom(value: unknown): boolean | null {
  if (typeof value === "boolean") return value;
  if (typeof value === "string") {
    const lowered = value.trim().toLowerCase();
    if (["true", "locked", "present", "ready", "ok"].includes(lowered)) return true;
    if (["false", "unlocked", "missing", "not_ready", "unavailable"].includes(lowered)) return false;
  }
  if (isRecord(value)) {
    const nested =
      boolFrom(value.present) ??
      boolFrom(value.ready) ??
      boolFrom(value.locked) ??
      boolFrom(value.status);
    return nested;
  }
  return null;
}

function numberFrom(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (isRecord(value)) {
    return numberFrom(value.count) ?? numberFrom(value.violations) ?? numberFrom(value.value);
  }
  return null;
}

function rawText(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function normalizeDiffStats(value: unknown): RedesignDiffStats | null {
  if (!isRecord(value)) return null;
  const files = numberFrom(value.files ?? value.file_count ?? value.fileCount);
  const insertions = numberFrom(value.insertions ?? value.insertions_count ?? value.additions);
  const deletions = numberFrom(value.deletions ?? value.deletions_count ?? value.removals);
  if (
    files === null ||
    insertions === null ||
    deletions === null ||
    files < 0 ||
    insertions < 0 ||
    deletions < 0
  ) {
    return null;
  }
  return {
    files: Math.floor(files),
    insertions: Math.floor(insertions),
    deletions: Math.floor(deletions),
  };
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => {
      if (typeof item === "string") return item.trim();
      if (isRecord(item)) return text(item.name) ?? text(item.id) ?? "";
      return "";
    })
    .filter(Boolean);
}

const TERMINAL_REDESIGN_STATUSES = new Set([
  "BLOCKED",
  "ROLLED_BACK",
  "ABORTED",
  "APPROVED",
  "APPROVED_READY_FOR_MERGE",
  "APPLIED",
  "ERROR",
  "FAILED",
]);

export function isTerminalRedesignStatus(status: string): boolean {
  return TERMINAL_REDESIGN_STATUSES.has(String(status).trim().toUpperCase());
}

const LOCAL_PREVIEW_HOSTS = new Set(["127.0.0.1", "localhost"]);

/** Accept only plain-http loopback preview URLs; reject javascript:/data:/remote hosts. */
function safePreviewServerUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (!/^http:\/\//i.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:") return null;
    if (parsed.username || parsed.password) return null;
    if (!LOCAL_PREVIEW_HOSTS.has(parsed.hostname)) return null;
    if (parsed.port && !/^\d{1,5}$/.test(parsed.port)) return null;
    return trimmed;
  } catch {
    return null;
  }
}

function normalizePreviewServer(value: unknown): NormalizedPreviewServer {
  const fallback: NormalizedPreviewServer = {
    active: false,
    url: null,
    port: null,
    status: "inactive",
  };
  if (!isRecord(value)) return fallback;
  const active = boolFrom(value.active ?? value.is_active) ?? false;
  const status = firstText(value, ["status", "state"]) ?? (active ? "active" : "inactive");
  const port = numberFrom(value.port ?? value.port_number);
  const url = safePreviewServerUrl(
    firstText(value, ["url", "preview_url", "previewUrl", "server_url"])
  );
  return { active, url, port, status };
}

function normalizeApplyResult(value: unknown): NormalizedApplyResult | null {
  if (!isRecord(value)) return null;
  return {
    applied: boolFrom(value.applied ?? value.success) ?? false,
    mergeCommit: firstText(value, ["merge_commit", "mergeCommit", "commit"]),
    rebuilt: boolFrom(value.rebuilt ?? value.rebuild) ?? false,
    restarted: boolFrom(value.restarted ?? value.restart) ?? false,
    detail: firstText(value, ["detail", "message", "error"]),
  };
}

export function normalizeRedesignCatalog(payload: unknown): NormalizedRedesignCatalog {
  const empty: NormalizedRedesignCatalog = {
    designMdPresent: false,
    agentsMdPresent: false,
    skills: [],
    maxActiveSkills: 3,
    mcpReady: false,
    mcpTools: [],
    ready: false,
    hasError: true,
  };
  if (!isRecord(payload) || "error" in payload) return empty;

  const readiness = isRecord(payload.readiness) ? payload.readiness : payload;
  const designRaw =
    readiness.design_md_present ??
    readiness.designMdPresent ??
    payload.design_md_present ??
    payload.designMdPresent ??
    readiness.design_md ??
    readiness.designMd ??
    readiness.design ??
    payload.design_md ??
    payload.designDoc ??
    payload.design;
  const agentsRaw =
    readiness.agents_md_present ??
    readiness.agentsMdPresent ??
    payload.agents_md_present ??
    payload.agentsMdPresent ??
    readiness.agents_md ??
    readiness.agentsMd ??
    readiness.agents ??
    payload.agents_md ??
    payload.agentsMd ??
    payload.agents;
  const designMdPresent = boolFrom(designRaw) ?? false;
  const agentsMdPresent = boolFrom(agentsRaw) ?? false;

  const skillSource = Array.isArray(payload.skills)
    ? payload.skills
    : Array.isArray(readiness.skills)
      ? readiness.skills
      : [];
  const skills: RedesignSkillReadiness[] = skillSource
    .filter(isRecord)
    .map((skill) => ({
      name: firstText(skill, ["name", "id"]) ?? "unnamed-skill",
      phase: firstText(skill, ["phase"]) ?? "general",
      conflictGroup:
        firstText(skill, ["conflict_group", "conflictGroup"]) ?? "",
    }));

  const mcpSource = isRecord(payload.mcp)
    ? payload.mcp
    : isRecord(readiness.mcp)
      ? readiness.mcp
      : null;
  const mcpTools = mcpSource
    ? stringList(mcpSource.tools ?? mcpSource.servers ?? mcpSource.tool_names)
    : stringList(payload.mcp_servers ?? payload.mcpServers ?? readiness.mcp_servers ?? readiness.mcpServers);
  const mcpReady = mcpSource
    ? (boolFrom(mcpSource.ready ?? mcpSource.available) ?? mcpTools.length > 0)
    : mcpTools.length > 0;

  const maxActiveRaw = numberFrom(payload.max_active_skills ?? payload.maxActiveSkills);
  const maxActiveSkills =
    maxActiveRaw !== null && maxActiveRaw >= 1 && maxActiveRaw <= 3
      ? Math.floor(maxActiveRaw)
      : 3;

  return {
    designMdPresent,
    agentsMdPresent,
    skills,
    maxActiveSkills,
    mcpReady,
    mcpTools,
    ready: designMdPresent && agentsMdPresent && skills.length > 0 && mcpReady,
    hasError: false,
  };
}

export function normalizeRedesignEvent(raw: unknown): RedesignEvent {
  if (!isRecord(raw)) {
    return { type: "EVENT", stageIndex: -1, label: "Event", message: "", timestamp: null };
  }
  const nested = isRecord(raw.payload) ? raw.payload : {};
  const rawType =
    firstText(raw, ["type", "event", "event_type", "eventType"]) ??
    firstText(nested, ["type", "event"]) ??
    "EVENT";
  const canonical = STAGE_ALIASES[rawType] ?? rawType;
  const stageIndex = STAGE_INDEX[canonical] ?? -1;
  const label =
    stageIndex >= 0
      ? REDESIGN_STAGES[stageIndex].label
      : rawType
          .toLowerCase()
          .replace(/_/g, " ")
          .replace(/\b\w/g, (char) => char.toUpperCase());
  const message =
    firstText(raw, ["message", "summary"]) ??
    firstText(nested, ["message", "summary", "delta"]) ??
    "";
  const timestamp =
    firstText(raw, ["timestamp", "at", "created_at", "time"]) ??
    firstText(nested, ["timestamp", "at"]);
  return { type: canonical, stageIndex, label, message, timestamp };
}

export function buildRedesignTimeline(events: RedesignEvent[]): RedesignTimelineStage[] {
  const reached = events.reduce(
    (max, event) => (event.stageIndex > max ? event.stageIndex : max),
    -1
  );
  const stages: RedesignTimelineStage[] = REDESIGN_STAGES.map((stage, index) => ({
    type: stage.type,
    label: stage.label,
    status: index < reached ? "complete" : index === reached ? "active" : "pending",
  }));
  for (const event of events) {
    if (event.stageIndex < 0) stages.push({ ...event, status: "event" });
  }
  return stages;
}

function normalizePreview(source: JsonRecord): RedesignPreview | null {
  const preview = isRecord(source.before_after_preview)
    ? source.before_after_preview
    : isRecord(source.beforeAfterPreview)
      ? source.beforeAfterPreview
      : isRecord(source.preview)
        ? source.preview
        : null;
  const before =
    firstText(source, ["before", "preview_before", "before_preview"]) ??
    (preview
      ? firstText(preview, ["before", "before_preview", "before_artifact_id", "beforeArtifactId"])
      : null);
  const after =
    firstText(source, ["after", "preview_after", "after_preview"]) ??
    (preview
      ? firstText(preview, ["after", "after_preview", "after_artifact_id", "afterArtifactId"])
      : null);
  const summary =
    firstText(source, ["preview_summary", "summary"]) ??
    (preview ? firstText(preview, ["summary"]) : null);
  const beforeArtifactId =
    (preview ? firstText(preview, ["before_artifact_id", "beforeArtifactId"]) : null) ?? before;
  const afterArtifactId =
    (preview ? firstText(preview, ["after_artifact_id", "afterArtifactId"]) : null) ?? after;
  const beforeImageUrl = preview
    ? firstText(preview, ["before_image_url", "beforeImageUrl"])
    : null;
  const afterImageUrl = preview
    ? firstText(preview, ["after_image_url", "afterImageUrl"])
    : null;
  const captureMode = preview ? firstText(preview, ["capture_mode", "captureMode"]) : null;
  if (
    !before &&
    !after &&
    !summary &&
    !beforeImageUrl &&
    !afterImageUrl &&
    !captureMode
  ) {
    return null;
  }
  return {
    before,
    after,
    summary,
    beforeArtifactId,
    afterArtifactId,
    beforeImageUrl,
    afterImageUrl,
    captureMode,
  };
}

export function normalizeRedesignRun(payload: unknown): NormalizedRedesignRun {
  const fallback: NormalizedRedesignRun = {
    runId: "",
    status: "UNKNOWN",
    targetSlice: null,
    branch: null,
    diffHash: null,
    wcagViolations: null,
    propsContractLocked: null,
    iterationsUsed: null,
    iterationsMax: 3,
    preview: null,
    mode: "dry_run",
    modelUsed: null,
    changedFiles: [],
    diffPreview: null,
    diffStats: null,
    toolParams: null,
    dryRun: true,
    isolatedWorktree: true,
    events: [],
    error: null,
    failureReason: null,
    modelProfile: "auto",
    previewServer: { active: false, url: null, port: null, status: "inactive" },
    applyResult: null,
  };
  if (!isRecord(payload)) {
    return { ...fallback, error: "No redesign run data available." };
  }
  if ("error" in payload && typeof payload.error === "string" && !payload.run && !payload.status) {
    return { ...fallback, status: "ERROR", error: payload.error };
  }

  const run = isRecord(payload.run) ? payload.run : payload;
  const packetSources = [
    isRecord(run.hitl_review) ? run.hitl_review : null,
    isRecord(run.hitlReview) ? run.hitlReview : null,
    isRecord(run.review_packet) ? run.review_packet : null,
    isRecord(run.reviewPacket) ? run.reviewPacket : null,
    isRecord(payload.hitl_review) ? payload.hitl_review : null,
  ].filter((value): value is JsonRecord => value !== null);
  const merged: JsonRecord = { ...run };
  for (const packet of packetSources) Object.assign(merged, packet);

  const eventsSource = Array.isArray(run.events)
    ? run.events
    : Array.isArray(payload.events)
      ? payload.events
      : [];
  const iterationsMaxRaw = numberFrom(
    merged.iterations_max ?? merged.iterationsMax ?? merged.max_iterations
  );
  const dryRun = boolFrom(merged.dry_run ?? merged.dryRun) ?? true;
  const modeRaw = firstText(merged, ["mode", "execution_mode", "executionMode"])?.toLowerCase();
  const mode =
    modeRaw === "live_edit" || modeRaw === "live-edit"
      ? "live_edit"
      : modeRaw === "dry_run" || modeRaw === "dry-run"
        ? "dry_run"
        : dryRun
          ? "dry_run"
          : "live_edit";

  const profileRaw = firstText(merged, ["model_profile", "modelProfile"])?.toLowerCase();
  const modelProfile: ModelProfile =
    profileRaw === "fast" || profileRaw === "deep" ? profileRaw : "auto";

  return {
    runId:
      firstText(merged, ["run_id", "runId", "id"]) ??
      firstText(run, ["run_id", "runId", "id"]) ??
      "",
    status:
      firstText(merged, ["status", "state"]) ??
      firstText(run, ["status", "state"]) ??
      "UNKNOWN",
    targetSlice:
      firstText(merged, ["target_slice", "targetSlice", "target"]) ??
      firstText(run, ["target_slice", "targetSlice", "target"]),
    branch: firstText(merged, ["branch", "worktree_branch", "worktreeBranch"]),
    diffHash: firstText(merged, ["diff_hash", "diffHash"]),
    wcagViolations: numberFrom(
      merged.wcag_violations ?? merged.wcagViolations ?? merged.wcag ?? merged.violations
    ),
    propsContractLocked: boolFrom(
      merged.props_contracts_preserved ??
        merged.propsContractsPreserved ??
        merged.props_contract_locked ??
        merged.propsContractLocked ??
        merged.contract_locked ??
        merged.props_contract
    ),
    iterationsUsed: numberFrom(
      merged.iterations_used ?? merged.iterationsUsed ?? merged.iterations ?? merged.iteration
    ),
    iterationsMax:
      iterationsMaxRaw !== null && iterationsMaxRaw >= 1 ? Math.floor(iterationsMaxRaw) : 3,
    preview: normalizePreview(merged),
    mode,
    modelUsed: firstText(merged, ["model_used", "modelUsed"]),
    changedFiles: stringList(merged.changed_files ?? merged.changedFiles),
    diffPreview: rawText(merged.diff_preview ?? merged.diffPreview),
    diffStats: normalizeDiffStats(merged.diff_stats ?? merged.diffStats),
    toolParams:
      merged.tool_params ?? merged.toolParameters ?? merged.raw_tool_params ?? merged.toolParams ?? null,
    dryRun,
    isolatedWorktree:
      boolFrom(merged.isolated_worktree ?? merged.isolatedWorktree) ?? true,
    events: eventsSource.map(normalizeRedesignEvent),
    failureReason:
      firstText(merged, ["failure_reason", "failureReason"]) ?? firstText(run, ["error"]),
    modelProfile,
    previewServer: normalizePreviewServer(merged.preview_server ?? merged.previewServer),
    applyResult: normalizeApplyResult(merged.apply_result ?? merged.applyResult),
    error: firstText(run, ["error"]) ?? firstText(payload, ["error"]),
  };
}

export function isPendingOwnerApproval(run: NormalizedRedesignRun | null): boolean {
  return run?.status === "PENDING_OWNER_APPROVAL";
}

export async function fetchRedesignCatalog(): Promise<NormalizedRedesignCatalog> {
  const payload = await bffFetch<unknown>("/api/redesign/catalog");
  return normalizeRedesignCatalog(payload);
}

export async function fetchRedesignRuns(): Promise<NormalizedRedesignRun[]> {
  const payload = await bffFetch<unknown>("/api/redesign/runs");
  const list = Array.isArray(payload)
    ? payload
    : isRecord(payload) && Array.isArray(payload.runs)
      ? payload.runs
      : isRecord(payload) && Array.isArray(payload.items)
        ? payload.items
        : [];
  return list.map(normalizeRedesignRun);
}

export async function startRedesignRun(input: {
  targetSlice: string;
  goal?: string;
  dryRun?: boolean;
  modelProfile?: ModelProfile;
}): Promise<NormalizedRedesignRun> {
  const body: Record<string, unknown> = {
    target_slice: input.targetSlice,
    dry_run: input.dryRun ?? true,
    model_profile: input.modelProfile ?? "auto",
  };
  if (input.goal?.trim()) body.goal = input.goal.trim();
  const payload = await bffFetch<unknown>("/api/redesign/runs", {
    method: "POST",
    body: JSON.stringify(body),
  });
  return normalizeRedesignRun(payload);
}

export async function approveRedesignRun(
  runId: string,
  reason = "Owner approved redesign package from AZARK console"
): Promise<NormalizedRedesignRun> {
  const normalizedReason = reason.trim() || "Owner approved redesign package from AZARK console";
  const payload = await bffFetch<unknown>(
    `/api/redesign/runs/${encodeURIComponent(runId)}/approve`,
    { method: "POST", body: JSON.stringify({ confirm: true, reason: normalizedReason }) }
  );
  return normalizeRedesignRun(payload);
}

export async function rollbackRedesignRun(
  runId: string,
  reason = "Owner requested atomic rollback from AZARK console"
): Promise<NormalizedRedesignRun> {
  const normalizedReason = reason.trim() || "Owner requested atomic rollback from AZARK console";
  const payload = await bffFetch<unknown>(
    `/api/redesign/runs/${encodeURIComponent(runId)}/rollback`,
    { method: "POST", body: JSON.stringify({ confirm: true, reason: normalizedReason }) }
  );
  return normalizeRedesignRun(payload);
}

export async function startRedesignPreview(
  runId: string,
  reason = "Owner started a live preview of the redesign worktree"
): Promise<NormalizedRedesignRun> {
  const normalizedReason =
    reason.trim() || "Owner started a live preview of the redesign worktree";
  const payload = await bffFetch<unknown>(
    `/api/redesign/runs/${encodeURIComponent(runId)}/preview-start`,
    { method: "POST", body: JSON.stringify({ confirm: true, reason: normalizedReason }) }
  );
  return normalizeRedesignRun(payload);
}

export async function stopRedesignPreview(
  runId: string,
  reason = "Owner stopped the live preview"
): Promise<NormalizedRedesignRun> {
  const normalizedReason = reason.trim() || "Owner stopped the live preview";
  const payload = await bffFetch<unknown>(
    `/api/redesign/runs/${encodeURIComponent(runId)}/preview-stop`,
    { method: "POST", body: JSON.stringify({ confirm: true, reason: normalizedReason }) }
  );
  return normalizeRedesignRun(payload);
}

export async function applyRedesignRun(
  runId: string,
  reason = "Owner applied the approved redesign to the main dashboard"
): Promise<NormalizedRedesignRun> {
  const normalizedReason =
    reason.trim() || "Owner applied the approved redesign to the main dashboard";
  const payload = await bffFetch<unknown>(
    `/api/redesign/runs/${encodeURIComponent(runId)}/apply`,
    { method: "POST", body: JSON.stringify({ confirm: true, reason: normalizedReason }) }
  );
  return normalizeRedesignRun(payload);
}
