import {
  MemoryOverviewResponse,
  MemoryInjectPayload,
  MemoryItem,
  MemoryPromotionRecord,
  MemoryPromotePayload,
  ResolvedContextPackage,
} from "@/types/memory";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function fetchMemoryOverview(): Promise<MemoryOverviewResponse> {
  return bffFetch<MemoryOverviewResponse>("/api/memory", {
    method: "GET",
  });
}

export async function injectMemoryNode(payload: MemoryInjectPayload): Promise<MemoryItem> {
  const data = await bffFetch<{ memory_item: MemoryItem }>("/api/memory", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return data.memory_item;
}

export async function queryMemoryKnowledge(query: string, memoryType?: string): Promise<MemoryItem[]> {
  const data = await bffFetch<{ results?: MemoryItem[] }>("/api/memory/query", {
    method: "POST",
    body: JSON.stringify({ query, limit: 10, memory_type: memoryType || undefined }),
  });
  return data.results || [];
}

export async function fetchMemoryPromotions(): Promise<MemoryPromotionRecord[]> {
  const data = await bffFetch<{ promotions?: MemoryPromotionRecord[] }>("/api/memory/promotions", {
    method: "GET",
  });
  return data.promotions || [];
}

export async function promoteMemoryRecord(payload: MemoryPromotePayload): Promise<MemoryPromotionRecord> {
  const data = await bffFetch<{ promotion: MemoryPromotionRecord }>("/api/memory/promotions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return data.promotion;
}

export async function rollbackMemoryRecord(
  promotionId: string,
  reason = "Rolled back by owner"
): Promise<MemoryPromotionRecord> {
  const data = await bffFetch<{ promotion: MemoryPromotionRecord }>(
    `/api/memory/promotions/${encodeURIComponent(promotionId)}/rollback`,
    {
      method: "POST",
      body: JSON.stringify({ reason }),
    }
  );
  return data.promotion;
}

export async function resolveProgressiveContext(
  query: string,
  depth: "L0" | "L1" | "L2" = "L1"
): Promise<ResolvedContextPackage> {
  return bffFetch<ResolvedContextPackage>("/api/memory/resolve-context", {
    method: "POST",
    body: JSON.stringify({ query, depth, limit: 4 }),
  });
}
