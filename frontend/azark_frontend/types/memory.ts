export type MemoryNodeType = "SEMANTIC_VECTOR" | "KNOWLEDGE_GRAPH" | "EPISODIC_FACT";

export interface MemoryItem {
  id: string;
  type: MemoryNodeType;
  store: string;
  subject: string;
  content: string;
  similarity: number;
  updatedAt: string;
}

export interface SubsystemStatus {
  mode: string;
  status: "HEALTHY" | "DEGRADED" | "OFFLINE";
  collection?: string;
  vector_count?: number;
  nodes_count?: number;
  records_count?: number;
  path?: string;
  zero_copy_ipc?: boolean;
}

export interface MemoryOverviewResponse {
  status: string;
  timestamp: string;
  subsystems: {
    semantic: SubsystemStatus;
    graph: SubsystemStatus;
    episodic: SubsystemStatus;
    shm_bridge: SubsystemStatus;
  };
  recent_memories: MemoryItem[];
}

export interface MemoryInjectPayload {
  type: MemoryNodeType;
  subject: string;
  content: string;
  agent_id?: string;
  metadata?: Record<string, unknown>;
}

export interface MemoryPromotionRecord {
  promotion_id: string;
  qdrant_point_id: string;
  target_tier: string;
  source_type: string;
  source_ref: string;
  subject: string;
  content: string;
  sensitivity: string;
  promoted_by: string;
  status: "ACTIVE" | "ROLLED_BACK";
  promoted_at: string;
  rolled_back_at?: string | null;
  rollback_reason?: string | null;
}

export interface MemoryPromotePayload {
  subject: string;
  content: string;
  target_tier?: string;
  source_type?: string;
  source_ref?: string;
  sensitivity?: string;
}

export interface ContextProvenanceItem {
  source_tier: "qdrant_personal" | "kiwix_offline" | "code_ast" | string;
  source_id: string;
  title: string;
  score: number;
  sensitivity: string;
  excerpt: string;
}

export interface ResolvedContextPackage {
  query: string;
  depth: "L0" | "L1" | "L2";
  retrieval_status: "grounded" | "none" | "failed";
  items: ContextProvenanceItem[];
  l0_summary: string;
  l1_context_block: string;
  l2_context_block: string;
  estimated_tokens: number;
}
