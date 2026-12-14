import { bffFetch } from "@/lib/bff/clientFetch";
import {
  AtlasDatasetItem,
  AtlasExperimentDetailResponse,
  AtlasExperimentRequestPayload,
  AtlasExperimentRequestResponse,
  AtlasExperimentSummary,
  AtlasStatusResponse,
  TabularDatasetProfile,
} from "@/types/atlas";

export async function fetchAtlasStatus(): Promise<AtlasStatusResponse> {
  return bffFetch<AtlasStatusResponse>("/api/atlas/status", { method: "GET" });
}

export async function fetchAtlasDatasets(): Promise<AtlasDatasetItem[]> {
  const data = await bffFetch<{ datasets: AtlasDatasetItem[] }>("/api/atlas/datasets", {
    method: "GET",
  });
  return Array.isArray(data.datasets) ? data.datasets : [];
}

export async function uploadAtlasDataset(
  filename: string,
  content: string,
  targetColumn?: string
): Promise<{ dataset_path: string; profile: TabularDatasetProfile }> {
  return bffFetch<{ dataset_path: string; profile: TabularDatasetProfile }>(
    "/api/atlas/datasets/upload",
    {
      method: "POST",
      body: JSON.stringify({
        filename,
        content,
        target_column: targetColumn || undefined,
      }),
    }
  );
}

export async function profileAtlasDataset(
  datasetPath: string,
  targetColumn?: string
): Promise<TabularDatasetProfile> {
  const data = await bffFetch<{ profile: TabularDatasetProfile }>("/api/atlas/datasets/profile", {
    method: "POST",
    body: JSON.stringify({
      dataset_path: datasetPath,
      target_column: targetColumn || undefined,
    }),
  });
  return data.profile;
}

export async function fetchAtlasExperiments(): Promise<AtlasExperimentSummary[]> {
  const data = await bffFetch<{ experiments: AtlasExperimentSummary[] }>("/api/atlas/experiments", {
    method: "GET",
  });
  return Array.isArray(data.experiments) ? data.experiments : [];
}

export async function fetchAtlasExperimentDetail(
  experimentId: string
): Promise<AtlasExperimentDetailResponse> {
  return bffFetch<AtlasExperimentDetailResponse>(
    `/api/atlas/experiments/${encodeURIComponent(experimentId)}`,
    { method: "GET" }
  );
}

export async function requestAtlasExperiment(
  payload: AtlasExperimentRequestPayload
): Promise<AtlasExperimentRequestResponse> {
  return bffFetch<AtlasExperimentRequestResponse>("/api/atlas/experiments", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function promoteAtlasExperimentToMemory(
  experimentId: string,
  note?: string
): Promise<{ status: string; promotion: Record<string, unknown> }> {
  return bffFetch<{ status: string; promotion: Record<string, unknown> }>(
    `/api/atlas/experiments/${encodeURIComponent(experimentId)}/promote`,
    {
      method: "POST",
      body: JSON.stringify({ sensitivity: "internal", note: note || undefined }),
    }
  );
}
