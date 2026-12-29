export type CognitiveAdvisoryMode = "off" | "shadow" | "advisory" | "unknown";

export type CognitiveConsolidationStatus =
  | "SKIPPED_INSUFFICIENT_DATA"
  | "DRY_RUN_PASS"
  | "DRY_RUN_REJECT"
  | "APPLIED"
  | "ROLLED_BACK"
  | "DENIED_FAIL_CLOSED"
  | "OFFLINE"
  | "FAILED"
  | "UNKNOWN";

export interface CognitiveAdvisoryMetrics {
  mode: CognitiveAdvisoryMode;
  circuit_open: boolean;
  consultations_total: number;
  shadow_agreements: number;
  advisory_reranks: number;
  fallbacks_total: number;
  outcomes_committed: number;
  outcomes_rejected_fail_closed: number;
  avg_consult_ms: number;
  shadow_agreement_pct: number | null;
}

export interface CognitiveConsolidationReport {
  status: CognitiveConsolidationStatus;
  dry_run: boolean;
  confirm: boolean;
  applied: boolean;
  available: boolean;
  version_before: number | null;
  version_after: number | null;
  receipts_analyzed: number;
  pruned_edges: number;
  stabilized_edges: number;
  baseline_score: number | null;
  candidate_score: number | null;
  regression_delta: number | null;
  structural_invariants_ok: boolean | null;
  rollback_verified: boolean | null;
  rejection_reason: string;
  pre_state_digest_hex: string;
  post_state_digest_hex: string;
  receipt: Record<string, unknown> | null;
  policy_clearance_id: string;
  reason: string;
  recorded_at: string;
  latency_ms: number;
  source: string;
}

export interface CognitiveEngineStatus {
  available: boolean;
  transport: string;
  endpoint: string;
  graph_version: number | null;
  graph_digest: string | null;
  active_sessions: number | null;
  read_only_advisory: boolean;
  baseline_vram_mb: number;
  engine_version: string;
  protocol_version: string;
  reason: string;
  advisory: CognitiveAdvisoryMetrics | null;
  last_consolidation: CognitiveConsolidationReport | null;
  degraded_reason?: string;
}

const VALID_ADVISORY_MODES = new Set<CognitiveAdvisoryMode>(["off", "shadow", "advisory"]);

const VALID_CONSOLIDATION_STATUSES = new Set<CognitiveConsolidationStatus>([
  "SKIPPED_INSUFFICIENT_DATA",
  "DRY_RUN_PASS",
  "DRY_RUN_REJECT",
  "APPLIED",
  "ROLLED_BACK",
  "DENIED_FAIL_CLOSED",
  "OFFLINE",
  "FAILED",
]);

const MAX_ENDPOINT_LENGTH = 72;
const SENSITIVE_PATH_PATTERN = /(?:\/(?:home|Users|root)\/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+)/i;
const MAX_DIGEST_LENGTH = 128;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value.trim() : fallback;
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function asNullableBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function asFiniteNumber(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function asNullableNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asNonNegativeInt(value: unknown): number {
  const num = asFiniteNumber(value, 0);
  return num >= 0 ? Math.trunc(num) : 0;
}

function asNullableInt(value: unknown): number | null {
  const num = asNullableNumber(value);
  return num === null ? null : Math.trunc(num);
}

function asDigest(value: unknown): string {
  const str = asString(value);
  if (!str) return "";
  return str.slice(0, MAX_DIGEST_LENGTH);
}

function asNullableDigest(value: unknown): string | null {
  const str = asDigest(value);
  return str || null;
}

export function truncateDigest(hex: string | null | undefined, head = 10, tail = 6): string {
  const clean = typeof hex === "string" ? hex.trim() : "";
  if (!clean) return "—";
  if (clean.length <= head + tail + 3) return clean;
  return `${clean.slice(0, head)}…${clean.slice(-tail)}`;
}

/**
 * Sanitize and bound the transport endpoint label so personal home directories
 * or overly verbose filesystem paths are never leaked to the browser UI.
 */
export function sanitizeCognitiveEndpoint(raw: unknown): string {
  const trimmed = asString(raw);
  if (!trimmed) return "";

  let cleaned = trimmed;
  if (SENSITIVE_PATH_PATTERN.test(cleaned)) {
    const schemeMatch = cleaned.match(/^([a-z][a-z0-9+.-]*:\/\/)(.*)$/i);
    const scheme = schemeMatch ? schemeMatch[1] : "";
    const rest = schemeMatch ? schemeMatch[2] : cleaned;
    const segments = rest.split(/[/\\]+/).filter(Boolean);
    const basename = segments.length > 0 ? segments[segments.length - 1] : "endpoint";
    cleaned = `${scheme}…/${basename}`;
  } else if (/^(?:unix:\/\/)?\/(?:tmp|var|run|opt|etc)\//i.test(cleaned) && cleaned.length > MAX_ENDPOINT_LENGTH) {
    const schemeMatch = cleaned.match(/^(unix:\/\/)(.*)$/i);
    const scheme = schemeMatch ? schemeMatch[1] : "";
    const rest = schemeMatch ? schemeMatch[2] : cleaned;
    const segments = rest.split(/[/\\]+/).filter(Boolean);
    const basename = segments.length > 0 ? segments[segments.length - 1] : "socket";
    cleaned = `${scheme}…/${basename}`;
  }

  if (cleaned.length > MAX_ENDPOINT_LENGTH) {
    return `${cleaned.slice(0, MAX_ENDPOINT_LENGTH - 1)}…`;
  }
  return cleaned;
}

export function normalizeAdvisoryMetrics(raw: unknown): CognitiveAdvisoryMetrics | null {
  if (!isRecord(raw)) return null;

  const rawMode = asString(raw.mode).toLowerCase() as CognitiveAdvisoryMode;
  const mode: CognitiveAdvisoryMode = VALID_ADVISORY_MODES.has(rawMode) ? rawMode : "unknown";
  const consultations_total = asNonNegativeInt(raw.consultations_total);
  const shadow_agreements = asNonNegativeInt(raw.shadow_agreements);

  const shadow_agreement_pct =
    shadow_agreements > 0 && consultations_total > 0
      ? Math.min(100, Math.round((shadow_agreements / consultations_total) * 1000) / 10)
      : null;

  return {
    mode,
    circuit_open: asBoolean(raw.circuit_open, false),
    consultations_total,
    shadow_agreements,
    advisory_reranks: asNonNegativeInt(raw.advisory_reranks),
    fallbacks_total: asNonNegativeInt(raw.fallbacks_total),
    outcomes_committed: asNonNegativeInt(raw.outcomes_committed),
    outcomes_rejected_fail_closed: asNonNegativeInt(raw.outcomes_rejected_fail_closed),
    avg_consult_ms: Math.max(0, Math.round(asFiniteNumber(raw.avg_consult_ms, 0) * 100) / 100),
    shadow_agreement_pct,
  };
}

export function normalizeConsolidationReport(raw: unknown): CognitiveConsolidationReport | null {
  if (!isRecord(raw)) return null;

  const rawStatus = asString(raw.status).toUpperCase() as CognitiveConsolidationStatus;
  const status: CognitiveConsolidationStatus = VALID_CONSOLIDATION_STATUSES.has(rawStatus)
    ? rawStatus
    : "UNKNOWN";

  return {
    status,
    dry_run: asBoolean(raw.dry_run, true),
    confirm: asBoolean(raw.confirm, false),
    applied: asBoolean(raw.applied, false),
    available: asBoolean(raw.available, false),
    version_before: asNullableInt(raw.version_before),
    version_after: asNullableInt(raw.version_after),
    receipts_analyzed: asNonNegativeInt(raw.receipts_analyzed),
    pruned_edges: asNonNegativeInt(raw.pruned_edges),
    stabilized_edges: asNonNegativeInt(raw.stabilized_edges),
    baseline_score: asNullableNumber(raw.baseline_score),
    candidate_score: asNullableNumber(raw.candidate_score),
    regression_delta: asNullableNumber(raw.regression_delta),
    structural_invariants_ok: asNullableBoolean(raw.structural_invariants_ok),
    rollback_verified: asNullableBoolean(raw.rollback_verified),
    rejection_reason: asString(raw.rejection_reason),
    pre_state_digest_hex: asDigest(raw.pre_state_digest_hex),
    post_state_digest_hex: asDigest(raw.post_state_digest_hex),
    receipt: isRecord(raw.receipt) ? raw.receipt : null,
    policy_clearance_id: asString(raw.policy_clearance_id),
    reason: asString(raw.reason),
    recorded_at: asString(raw.recorded_at),
    latency_ms: Math.max(0, Math.round(asFiniteNumber(raw.latency_ms, 0) * 100) / 100),
    source: asString(raw.source),
  };
}

export function normalizeCognitiveStatus(raw: unknown): CognitiveEngineStatus {
  if (!isRecord(raw)) {
    return buildOfflineCognitiveStatus("invalid_payload");
  }

  return {
    available: asBoolean(raw.available, false),
    transport: asString(raw.transport, "unknown") || "unknown",
    endpoint: sanitizeCognitiveEndpoint(raw.endpoint),
    graph_version: asNullableInt(raw.graph_version),
    graph_digest: asNullableDigest(raw.graph_digest),
    active_sessions: asNullableInt(raw.active_sessions),
    read_only_advisory: asBoolean(raw.read_only_advisory, true),
    baseline_vram_mb: Math.max(0, asFiniteNumber(raw.baseline_vram_mb, 0)),
    engine_version: asString(raw.engine_version),
    protocol_version: asString(raw.protocol_version),
    reason: asString(raw.reason),
    advisory: normalizeAdvisoryMetrics(raw.advisory),
    last_consolidation: normalizeConsolidationReport(raw.last_consolidation),
    ...(asString(raw.degraded_reason) ? { degraded_reason: asString(raw.degraded_reason) } : {}),
  };
}

export function buildOfflineCognitiveStatus(
  reason = "backend_unreachable",
  degradedReason?: string
): CognitiveEngineStatus {
  return {
    available: false,
    transport: "unknown",
    endpoint: "",
    graph_version: null,
    graph_digest: null,
    active_sessions: null,
    read_only_advisory: true,
    baseline_vram_mb: 0,
    engine_version: "",
    protocol_version: "",
    reason,
    advisory: null,
    last_consolidation: null,
    ...(degradedReason ? { degraded_reason: degradedReason } : {}),
  };
}

export function buildOfflineConsolidationReport(params: {
  dry_run: boolean;
  confirm: boolean;
  policy_clearance_id: string;
  reason: string;
  rejection_reason: string;
  source?: string;
}): CognitiveConsolidationReport {
  return {
    status: "OFFLINE",
    dry_run: params.dry_run,
    confirm: params.confirm,
    applied: false,
    available: false,
    version_before: null,
    version_after: null,
    receipts_analyzed: 0,
    pruned_edges: 0,
    stabilized_edges: 0,
    baseline_score: null,
    candidate_score: null,
    regression_delta: null,
    structural_invariants_ok: null,
    rollback_verified: null,
    rejection_reason: params.rejection_reason,
    pre_state_digest_hex: "",
    post_state_digest_hex: "",
    receipt: null,
    policy_clearance_id: params.policy_clearance_id,
    reason: params.reason,
    recorded_at: new Date().toISOString(),
    latency_ms: 0,
    source: params.source ?? "bff",
  };
}
