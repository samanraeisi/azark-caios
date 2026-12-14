import type { OperatorTaskRecord } from "@/services/operatorApi";

export type ChatSender = "user" | "hermes" | "system";

export interface ChatSourceItem {
  source: string;
  title?: string;
  tier?: string;
  score: number;
}

export interface ChatMessage {
  thinkingSteps?: Array<{ time: string; stage: string; detail: string }>;
  id: string;
  sender: ChatSender;
  text: string;
  time: string;
  route?: string;
  agent?: string;
  latencyMs?: number;
  retrievalStatus?: "grounded" | "none" | "failed";
  sources?: ChatSourceItem[];
  task?: OperatorTaskRecord;
}

export interface InstructRequestPayload {
  instruction: string;
  target_agent?: string;
}

export interface InstructApiResponse {
  status: string;
  result: string;
  agent_used: string;
  trace_id?: string;
  retrieval_status?: "grounded" | "none" | "failed";
  sources?: ChatSourceItem[];
}

export interface PresetScenario {
  id: string;
  badge: string;
  badgeColor: string;
  title: string;
  prompt: string;
  route: string;
}
