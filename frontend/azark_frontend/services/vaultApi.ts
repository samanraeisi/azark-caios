import { bffFetch } from "@/lib/bff/clientFetch";
import type {
  VaultBacklink,
  VaultConfidence,
  VaultGraphData,
  VaultNoteRecord,
  VaultNoteType,
} from "@/lib/vault/vaultEngine";

export interface VaultIndexResponse {
  vaultDir: string;
  notes: VaultNoteRecord[];
  backlinks: Record<string, VaultBacklink[]>;
  graph: VaultGraphData;
  aliasMap: Record<string, string>;
}

export interface SaveVaultNotePayload {
  slug?: string;
  title?: string;
  type?: VaultNoteType;
  aliases?: string[];
  tags?: string[];
  confidence?: VaultConfidence;
  source_task_id?: string | null;
  evidence_refs?: string[];
  body?: string;
  rawMarkdown?: string;
}

export async function fetchVaultIndex(): Promise<VaultIndexResponse> {
  return bffFetch<VaultIndexResponse>("/api/vault", { method: "GET" });
}

export async function createVaultNote(
  payload: SaveVaultNotePayload
): Promise<{ note: VaultNoteRecord }> {
  return bffFetch<{ note: VaultNoteRecord }>("/api/vault", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateVaultNote(
  slug: string,
  payload: SaveVaultNotePayload
): Promise<{ note: VaultNoteRecord }> {
  return bffFetch<{ note: VaultNoteRecord }>(`/api/vault/${encodeURIComponent(slug)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function deleteVaultNote(
  slug: string
): Promise<{ deleted: boolean; slug: string }> {
  return bffFetch<{ deleted: boolean; slug: string }>(
    `/api/vault/${encodeURIComponent(slug)}`,
    { method: "DELETE" }
  );
}
