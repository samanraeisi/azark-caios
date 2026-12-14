"use client";
/**
 * AZARK OS — Centralized Human-in-the-Loop Approval Queue Hook (PA-APR-01)
 * Consumes the shared AzarkStreamProvider and reconciles durable state via BFF REST.
 */

import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import {
  PendingApprovalRequest,
  ApprovalDecisionAction,
  ApprovalDecisionResult,
} from "@/types/permissions";
import {
  fetchPendingApprovals,
  submitApprovalDecision,
} from "@/services/permissionsApi";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";

export function useApprovalInterceptor() {
  const { status: streamStatus, subscribe } = useAzarkStreamControl();

  const [pendingRequests, setPendingRequests] = useState<PendingApprovalRequest[]>([]);
  const [selectedRequestId, setSelectedRequestId] = useState<string | null>(null);
  const [isModalOpen, setIsModalOpen] = useState<boolean>(false);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [lastResolvedResult, setLastResolvedResult] = useState<ApprovalDecisionResult | null>(null);

  const knownRequestIdsRef = useRef<Set<string>>(new Set());

  const refreshPending = useCallback(async () => {
    try {
      const data = await fetchPendingApprovals(50);
      const list = Array.isArray(data.pending_requests) ? data.pending_requests : [];
      setPendingRequests(list);

      const currentIds = new Set(list.map((r) => r.request_id));
      let newlyArrived: PendingApprovalRequest | null = null;
      for (const item of list) {
        if (!knownRequestIdsRef.current.has(item.request_id)) {
          newlyArrived = item;
          break;
        }
      }
      knownRequestIdsRef.current = currentIds;

      if (list.length === 0) {
        setIsModalOpen(false);
        setSelectedRequestId(null);
      } else if (newlyArrived) {
        setSelectedRequestId(newlyArrived.request_id);
        setIsModalOpen(true);
      } else {
        setSelectedRequestId((prev) =>
          prev && currentIds.has(prev) ? prev : list[0].request_id
        );
      }
    } catch {
      // Retain last known queue on transient poll failure
    }
  }, []);

  const handleDecision = useCallback(
    async (requestId: string, decision: ApprovalDecisionAction, reason?: string) => {
      setIsSubmitting(true);
      setActionError(null);
      try {
        const result = await submitApprovalDecision({
          request_id: requestId,
          decision,
          reason,
        });
        setLastResolvedResult(result);

        setPendingRequests((prev) => {
          const remaining = prev.filter((r) => r.request_id !== requestId);
          if (remaining.length === 0) {
            setIsModalOpen(false);
            setSelectedRequestId(null);
          } else {
            setSelectedRequestId(remaining[0].request_id);
          }
          return remaining;
        });

        await refreshPending();
        return result;
      } catch (err: unknown) {
        setActionError(err instanceof Error ? err.message : "Failed to submit decision.");
        await refreshPending();
        throw err;
      } finally {
        setIsSubmitting(false);
      }
    },
    [refreshPending]
  );

  // Non-destructive dismissal: closes modal without discarding pending queue items
  const dismissModal = useCallback(() => {
    setIsModalOpen(false);
  }, []);

  const openRequestModal = useCallback((requestId?: string) => {
    if (requestId) {
      setSelectedRequestId(requestId);
    }
    setIsModalOpen(true);
  }, []);

  // Reconcile on mount and only when WebSocket transitions to CONNECTED
  const hasMountedRef = useRef(false);
  useEffect(() => {
    if (hasMountedRef.current && streamStatus !== "CONNECTED") return;
    hasMountedRef.current = true;
    const t = setTimeout(() => {
      void refreshPending();
    }, 0);
    return () => clearTimeout(t);
  }, [refreshPending, streamStatus]);

  // Subscribe to approval lifecycle events on shared stream
  useEffect(() => {
    const unsubscribe = subscribe("*", (evt) => {
      if (
        evt.eventType === "security.approval_required" ||
        evt.eventType === "security.approval_approved" ||
        evt.eventType === "security.approval_rejected"
      ) {
        refreshPending();
      }
    });
    return unsubscribe;
  }, [subscribe, refreshPending]);

  // Adaptive fallback polling (45s when WS connected & event-driven, 8s when disconnected; paused in hidden tabs)
  useEffect(() => {
    let reconcileTimer: ReturnType<typeof setTimeout> | undefined;
    if (streamStatus === "CONNECTED") {
      // Reconcile pending approvals immediately upon WebSocket connect/reconnect (AZARK-FE-SPEC 9.3)
      reconcileTimer = setTimeout(() => void refreshPending(), 0);
    }
    const intervalMs = streamStatus === "CONNECTED" ? 45000 : 8000;
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refreshPending();
    }, intervalMs);
    return () => {
      clearInterval(timer);
      if (reconcileTimer) clearTimeout(reconcileTimer);
    };
  }, [streamStatus, refreshPending]);

  const activeModalRequest = useMemo(() => {
    if (!isModalOpen || pendingRequests.length === 0) return null;
    if (selectedRequestId) {
      const matched = pendingRequests.find((r) => r.request_id === selectedRequestId);
      if (matched) return matched;
    }
    return pendingRequests[0] || null;
  }, [isModalOpen, pendingRequests, selectedRequestId]);

  return {
    pendingRequests,
    activeModalRequest,
    isModalOpen,
    openRequestModal,
    dismissModal,
    setActiveModalRequest: (req: PendingApprovalRequest | null) => {
      if (req) {
        setSelectedRequestId(req.request_id);
        setIsModalOpen(true);
      } else {
        setIsModalOpen(false);
      }
    },
    handleDecision,
    refreshPending,
    isSubmitting,
    actionError,
    lastResolvedResult,
  };
}
