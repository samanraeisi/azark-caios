import { NetworkStatusResponse, OverrideResponse, NetworkProfileType } from "@/types/security";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function fetchNetworkStatus(params?: {
  profile?: string;
  task_id?: string;
  limit?: number;
}): Promise<NetworkStatusResponse> {
  const searchParams = new URLSearchParams();
  if (params?.profile) searchParams.set("profile", params.profile);
  if (params?.task_id) searchParams.set("task_id", params.task_id);
  if (params?.limit) searchParams.set("limit", params.limit.toString());

  const queryString = searchParams.toString();
  const path = queryString
    ? `/api/security/network/status?${queryString}`
    : "/api/security/network/status";

  return bffFetch<NetworkStatusResponse>(path, {
    method: "GET",
  });
}

export async function updateNetworkOverride(payload: {
  override_profile?: NetworkProfileType;
  clear_override?: boolean;
}): Promise<OverrideResponse> {
  return bffFetch<OverrideResponse>("/api/security/network/override", {
    method: "POST",
    body: JSON.stringify({
      ...payload,
      confirmed: true,
    }),
  });
}
