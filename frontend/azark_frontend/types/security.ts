export type NetworkProfileType = 'open_bridge' | 'sentinel_egress' | 'isolated';

export interface NetworkAuditEvent {
  event_id: string;
  timestamp: string;
  session_id: string;
  task_id: string;
  requested_profile: NetworkProfileType;
  authorized_profile: NetworkProfileType;
  effective_network_mode: string;
  decision_source: 'system_default' | 'owner_override' | 'task_request' | 'security_escalation';
  reason?: string | null;
  is_unrestricted: boolean;
  injected_destinations_count: number;
  masked_env_keys: string[];
}

export interface NetworkStatusResponse {
  current_default_profile: NetworkProfileType;
  owner_override: NetworkProfileType | null;
  available_profiles: NetworkProfileType[];
  presets_catalog: string[];
  operational_balance_mode: boolean;
  recent_audit_events: NetworkAuditEvent[];
}

export interface OverrideResponse {
  status: string;
  active_owner_override: NetworkProfileType | null;
  audit_event_id: string;
}
