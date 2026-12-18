export type DefenseBadgeState = "active" | "dry-run" | "degraded" | "unavailable";

export interface DefensePillarStatus {
  id: string;
  label: string;
  status: DefenseBadgeState;
  detail: string;
}

export interface NormalizedDefenseStatus {
  version: string | null;
  pillars: DefensePillarStatus[];
  hasError: boolean;
}

type JsonRecord = Record<string, unknown>;

const PILLARS = [
  { id: "mcp_hash_pinning", label: "MCP SHA-256 Pinning" },
  { id: "privacy_gate", label: "Privacy Gate (D0–D3)" },
  { id: "ifc_policy_gate", label: "IFC PolicyGate" },
  { id: "flowsh_sandbox", label: "Flowsh Shell Sandbox" },
  { id: "living_memory", label: "Living Memory" },
  { id: "skill_router", label: "Meta-Skill Router" },
  { id: "nightly_evolution", label: "Nightly Evolution" },
] as const;

function isRecord(value: unknown): value is JsonRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function safeText(value: unknown, fallback: string): string {
  if (typeof value !== "string") return fallback;
  const normalized = value.trim().replace(/[\u0000-\u001f\u007f]/g, "");
  return normalized.length > 0 && normalized.length <= 32 ? normalized : fallback;
}

function status(
  id: string,
  label: string,
  state: DefenseBadgeState,
  detail: string
): DefensePillarStatus {
  return { id, label, status: state, detail };
}

function unavailablePillars(): DefensePillarStatus[] {
  return PILLARS.map((pillar) =>
    status(pillar.id, pillar.label, "unavailable", "Telemetry unavailable")
  );
}

export function normalizeV2DefenseStatus(payload: unknown): NormalizedDefenseStatus {
  if (!isRecord(payload) || !isRecord(payload.defenses) || "error" in payload) {
    return { version: null, pillars: unavailablePillars(), hasError: true };
  }

  const defenses = payload.defenses;
  const mcp = isRecord(defenses.mcp_hash_pinning) ? defenses.mcp_hash_pinning : null;
  const privacy = isRecord(defenses.privacy_gate) ? defenses.privacy_gate : null;
  const ifc = isRecord(defenses.ifc_policy_gate) ? defenses.ifc_policy_gate : null;
  const sandbox = isRecord(defenses.flowsh_sandbox) ? defenses.flowsh_sandbox : null;
  const memory = isRecord(defenses.living_memory) ? defenses.living_memory : null;
  const skills = isRecord(defenses.skill_router) ? defenses.skill_router : null;
  const nightly = isRecord(defenses.nightly_evolution) ? defenses.nightly_evolution : null;

  const pillars: DefensePillarStatus[] = [
    status(
      PILLARS[0].id,
      PILLARS[0].label,
      !mcp
        ? "unavailable"
        : mcp.enabled === true && typeof mcp.mode === "string" &&
            typeof mcp.pinned_count === "number" &&
            Number.isFinite(mcp.pinned_count) && mcp.pinned_count >= 0
          ? "active"
          : mcp.enabled === false
            ? "degraded"
            : "unavailable",
      mcp
        ? `${safeText(mcp.mode, "unknown")} mode · ${
            typeof mcp.pinned_count === "number" && Number.isFinite(mcp.pinned_count)
              ? Math.max(0, Math.floor(mcp.pinned_count))
              : "—"
          } pinned`
        : "Telemetry unavailable"
    ),
    status(
      PILLARS[1].id,
      PILLARS[1].label,
      !privacy
        ? "unavailable"
        : privacy.enabled === true &&
            privacy.d3_egress_blocked === true &&
            privacy.egress_mode === "LOCAL_ONLY"
          ? "active"
          : privacy.enabled === false ||
              privacy.d3_egress_blocked === false ||
              (typeof privacy.egress_mode === "string" &&
                privacy.egress_mode !== "LOCAL_ONLY")
            ? "degraded"
            : "unavailable",
      privacy
        ? `D3 ${
            privacy.d3_egress_blocked === true ? "local-only" : "lock degraded"
          } · ${safeText(privacy.egress_mode, "unknown")}`
        : "Telemetry unavailable"
    ),
    status(
      PILLARS[2].id,
      PILLARS[2].label,
      !ifc
        ? "unavailable"
        : ifc.enabled === true && typeof ifc.active_engine === "string"
          ? ifc.active_engine === "FlowEngine"
            ? "active"
            : "degraded"
          : ifc.enabled === false
            ? "degraded"
            : "unavailable",
      ifc ? safeText(ifc.active_engine, "Engine unavailable") : "Telemetry unavailable"
    ),
    status(
      PILLARS[3].id,
      PILLARS[3].label,
      !sandbox
        ? "unavailable"
        : sandbox.enabled === true && sandbox.bwrap_available === true
          ? "active"
          : sandbox.enabled === false || sandbox.bwrap_available === false
            ? "degraded"
            : "unavailable",
      sandbox
        ? sandbox.bwrap_available === true
          ? "bwrap available"
          : "bwrap unavailable"
        : "Telemetry unavailable"
    ),
    status(
      PILLARS[4].id,
      PILLARS[4].label,
      !memory
        ? "unavailable"
        : memory.bitemporal_enabled === true &&
            memory.amemguard_enabled === true &&
            memory.retrieval_acl_enabled === true
          ? "active"
          : Object.values(memory).some((value) => value === false)
            ? "degraded"
            : "unavailable",
      memory
        ? `Bi-Temporal ${memory.bitemporal_enabled === true ? "on" : "off"} · A-MemGuard ${
            memory.amemguard_enabled === true ? "on" : "off"
          } · Retrieval ACL ${memory.retrieval_acl_enabled === true ? "on" : "off"}`
        : "Telemetry unavailable"
    ),
    status(
      PILLARS[5].id,
      PILLARS[5].label,
      !skills
        ? "unavailable"
        : skills.enabled === true &&
            skills.meta_skill_compiler === true &&
            typeof skills.max_active_skills === "number" &&
            Number.isInteger(skills.max_active_skills) &&
            skills.max_active_skills > 0 &&
            skills.max_active_skills <= 3
          ? "active"
          : skills.enabled === false ||
              skills.meta_skill_compiler === false ||
              (typeof skills.max_active_skills === "number" &&
                skills.max_active_skills > 3)
            ? "degraded"
            : "unavailable",
      skills
        ? `Cap ${
            typeof skills.max_active_skills === "number" &&
            Number.isFinite(skills.max_active_skills)
              ? Math.max(0, Math.floor(skills.max_active_skills))
              : "—"
          } active · Compiler ${skills.meta_skill_compiler === true ? "on" : "off"}`
        : "Telemetry unavailable"
    ),
    status(
      PILLARS[6].id,
      PILLARS[6].label,
      !nightly
        ? "unavailable"
        : nightly.sleep_gate_ready === false
          ? "degraded"
          : nightly.enabled === false && nightly.mode === "dry_run" &&
              nightly.sleep_gate_ready === true
            ? "dry-run"
            : nightly.enabled === true && nightly.sleep_gate_ready === true
              ? "active"
              : "unavailable",
      nightly
        ? `${safeText(nightly.mode, nightly.enabled === true ? "enabled" : "disabled")} · SleepGate ${
            nightly.sleep_gate_ready === true ? "ready" : "not ready"
          }`
        : "Telemetry unavailable"
    ),
  ];

  const version =
    typeof payload.version === "string" && /^[A-Za-z0-9._-]{1,32}$/.test(payload.version)
      ? payload.version
      : null;
  return {
    version,
    pillars,
    hasError: pillars.some((pillar) => pillar.status === "unavailable"),
  };
}

export function defenseBadgeLabel(state: DefenseBadgeState): string {
  switch (state) {
    case "active":
      return "Active";
    case "dry-run":
      return "Dry-Run";
    case "degraded":
      return "Degraded";
    case "unavailable":
      return "Unavailable";
  }
}

export function defenseBadgeTone(state: DefenseBadgeState): string {
  switch (state) {
    case "active":
      return "border-emerald-400/30 bg-emerald-400/10 text-emerald-300";
    case "dry-run":
      return "border-sky-400/30 bg-sky-400/10 text-sky-300";
    case "degraded":
      return "border-amber-400/30 bg-amber-400/10 text-amber-300";
    case "unavailable":
      return "border-rose-400/30 bg-rose-400/10 text-rose-300";
  }
}
