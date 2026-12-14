import { DagActiveResponse } from "@/types/dag";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function fetchActiveDag(): Promise<DagActiveResponse> {
  return bffFetch<DagActiveResponse>("/api/dag/active", {
    method: "GET",
  });
}
