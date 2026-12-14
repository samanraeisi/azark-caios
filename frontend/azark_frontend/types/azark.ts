export type AzarkEventType =
  | "connection_ack"
  | "task.started"
  | "tool.invoked"
  | "final_response"
  | "task.completed"
  | "task.failed"
  | string;

export interface AzarkEventPayload {
  task_id?: string;
  response?: string;
  status?: "success" | "failed" | "authenticated" | string;
  tool_name?: string;
  error?: string;
  [key: string]: unknown;
}

export interface AzarkStreamEvent {
  type: AzarkEventType;
  source: "nexus" | "hermes" | string;
  data: AzarkEventPayload;
  time?: string;
  trace_id?: string;
}

export interface InstructResponse {
  status: string;
  result: string;
  agent_used: string;
  trace_id: string | null;
}
