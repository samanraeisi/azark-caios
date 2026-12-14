export type TaskStatus =
  | "PENDING"
  | "EXECUTING"
  | "COMPLETED"
  | "FAILED"
  | "BLOCKED"
  | "PAUSED_FOR_APPROVAL";

export interface DagNode {
  id: string;
  name: string;
  action: string;
  agent_id?: string;
  risk_level?: string;
  requires_human_approval?: boolean;
  wave_index?: number;
  dependencies: string[];
  status: TaskStatus;
  impacted_entities?: string[];
}

export interface DagPlan {
  plan_id: string;
  task_id?: string;
  version: number;
  goal: string;
  status: string;
  created_at: string;
  updated_at?: string;
  steps: DagNode[];
}

export interface DagActiveResponse {
  status: string;
  source?: string;
  active_plan: DagPlan | null;
}
