/**
 * AZARK OS - Permissions & Human-in-the-Loop Domain Types (AG10-02-B)
 * Strictly typed schema matching authoritative FastAPI backend contracts.
 */

import type { StepUpPayload } from "@/lib/webauthn";

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "FAILED";

export type ApprovalRiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type ApprovalDecisionAction = "approve" | "reject";

export interface PendingApprovalRequest {
  request_id: string;
  task_id: string;
  session_id: string;
  tool_name: string;
  tool_title?: string | null;
  tool_kind?: string | null;
  tool_arguments: Record<string, unknown>;
  action_fingerprint: string;
  status: ApprovalStatus;
  requested_at: string;
  expires_at: string;
  risk_level: ApprovalRiskLevel;
}

export interface PendingApprovalsResponse {
  status: string;
  count: number;
  pending_requests: PendingApprovalRequest[];
}

export interface ApprovalDetailResponse {
  status: string;
  request: {
    request_id: string;
    task_id: string;
    session_id: string;
    tool_name: string;
    tool_arguments: Record<string, unknown>;
    action_fingerprint: string;
    status: ApprovalStatus;
    requested_at: string;
    expires_at: string;
    decided_at?: string | null;
    decided_by?: string | null;
    decision_reason?: string | null;
  };
}

export interface ApprovalDecisionPayload {
  request_id: string;
  decision: ApprovalDecisionAction;
  reason?: string;
  step_up?: StepUpPayload;
}

export interface ApprovalDecisionResult {
  status: "APPROVED" | "REJECTED";
  request_id: string;
  grant_id?: string | null;
  tool_name?: string;
  message: string;
}

export interface ApprovalEventPayload {
  request_id: string;
  task_id?: string;
  grant_id?: string;
  tool_name?: string;
  decided_by?: string;
  reason?: string;
}
