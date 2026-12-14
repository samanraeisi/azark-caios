export type ModelSource = "app_document" | "android_asset";

export interface ModelManifestEntry {
  readonly id: string;
  readonly fileName: string;
  readonly sha256: string;
  readonly source: ModelSource;
}

export interface ModelManifest {
  readonly version: 1;
  readonly models: readonly ModelManifestEntry[];
}

export const PINNED_MODEL_MANIFEST: ModelManifest = Object.freeze({
  version: 1,
  models: Object.freeze([]),
});

const SHA256_PATTERN = /^[a-f0-9]{64}$/;
const MODEL_FILE_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,126}\.gguf$/i;

export function getModelProvisioningStatus(
  modelId: string,
  manifest: ModelManifest = PINNED_MODEL_MANIFEST
): { configured: boolean; message: string } {
  if (manifest.version !== 1 || !Array.isArray(manifest.models)) {
    return { configured: false, message: "The pinned model manifest is invalid." };
  }

  const entry = manifest.models.find((model) => model.id === modelId);
  if (!entry) {
    return {
      configured: false,
      message: `Model "${modelId}" is not configured in the pinned manifest. No model weights are bundled.`,
    };
  }
  if (
    !entry.id ||
    !MODEL_FILE_PATTERN.test(entry.fileName) ||
    !SHA256_PATTERN.test(entry.sha256) ||
    (entry.source !== "app_document" && entry.source !== "android_asset")
  ) {
    return { configured: false, message: `Model "${modelId}" has an invalid pinned manifest entry.` };
  }
  return { configured: true, message: `Model "${modelId}" is pinned and ready for verification.` };
}

export async function verifyModelArtifact(
  modelId: string,
  filePath: string,
  documentDirectory: string,
  manifest: ModelManifest,
  hashFile: (path: string) => Promise<string>
): Promise<void> {
  const status = getModelProvisioningStatus(modelId, manifest);
  if (!status.configured) throw new Error(status.message);

  const entry = manifest.models.find((model) => model.id === modelId);
  if (!entry) {
    throw new Error(`Model "${modelId}" does not have a trusted local artifact source.`);
  }

  const root = documentDirectory.replace(/\/+$/, "");
  const trustedPath = `${root}/${entry.fileName}`;
  if (!root || filePath !== trustedPath) {
    throw new Error(`Model "${modelId}" is outside its configured application storage path.`);
  }

  const actualHash = (await hashFile(filePath)).toLowerCase();
  if (!SHA256_PATTERN.test(actualHash)) {
    throw new Error(`Model "${modelId}" could not be verified with a valid SHA-256 digest.`);
  }
  if (actualHash !== entry.sha256) {
    throw new Error(`Model "${modelId}" failed its pinned SHA-256 integrity check.`);
  }
}
