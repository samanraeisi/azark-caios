import {
  PendingApprovalsResponse,
  ApprovalDetailResponse,
  ApprovalDecisionPayload,
  ApprovalDecisionResult,
} from "@/types/permissions";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function fetchPendingApprovals(limit: number = 25): Promise<PendingApprovalsResponse> {
  return bffFetch<PendingApprovalsResponse>(`/api/permissions/pending?limit=${limit}`, {
    method: "GET",
  });
}

export async function fetchApprovalDetail(requestId: string): Promise<ApprovalDetailResponse> {
  return bffFetch<ApprovalDetailResponse>(`/api/permissions/${encodeURIComponent(requestId)}`, {
    method: "GET",
  });
}

export async function submitApprovalDecision(
  payload: ApprovalDecisionPayload
): Promise<ApprovalDecisionResult> {
  return bffFetch<ApprovalDecisionResult>("/api/permissions/decision", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
