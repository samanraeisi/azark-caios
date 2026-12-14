import { NomadVaultStatus, NomadSearchResponse } from "@/types/nomad";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function fetchNomadStatus(): Promise<NomadVaultStatus> {
  const data = await bffFetch<{ vault: NomadVaultStatus }>("/api/nomad/status", {
    method: "GET",
  });
  return data.vault;
}

export async function searchNomadVault(query: string, limit: number = 5): Promise<NomadSearchResponse> {
  return bffFetch<NomadSearchResponse>(
    `/api/nomad/search?q=${encodeURIComponent(query)}&limit=${limit}`,
    { method: "GET" }
  );
}
