import { bffFetch } from "@/lib/bff/clientFetch";

export interface VoiceWakeInfo {
  attempted: boolean;
  started: boolean;
  healthy: boolean;
  skipped_reason: string | null;
  detail: string | null;
}

export interface VoiceStatusResponse {
  status: string;
  timestamp: string;
  data_state: "real" | "degraded";
  ready: boolean;
  local_voice_ready?: boolean;
  on_demand_standby?: boolean;
  voice_autostart_enabled?: boolean;
  speaches_healthy?: boolean;
  voice_wake?: VoiceWakeInfo;
  base_url: string;
  installed_models: string[];
  stt_ready: boolean;
  tts_en_ready: boolean;
  tts_fa_ready: boolean;
  elevenlabs_ready?: boolean;
  elevenlabs_custom_voice?: boolean;
  network_isolated?: boolean;
  active_tts_provider?: "elevenlabs" | "speaches" | "unavailable";
  defaults: {
    stt_model: string;
    tts_en_model: string;
    tts_en_voice: string;
    tts_fa_model: string;
    tts_fa_voice: string;
    elevenlabs_model?: string;
    elevenlabs_voice_configured?: boolean;
    elevenlabs_voice_id_preview?: string;
  };
  error: string | null;
}

export interface VoiceTranscribeResponse {
  status: string;
  text: string;
  model: string;
  language: string;
  latency_ms: number;
}

export interface SynthesizedSpeechResult {
  blob: Blob;
  model: string;
  lang: string;
  provider: string;
  fallback: string;
}

export async function fetchVoiceStatus(): Promise<VoiceStatusResponse> {
  return bffFetch<VoiceStatusResponse>("/api/voice/status", { method: "GET" });
}

/**
 * Lazily wakes the local azark_speaches engine (serialized server-side) and
 * returns the fresh status payload. Idempotent: a no-op when already up.
 */
export async function ensureVoiceEngine(): Promise<VoiceStatusResponse> {
  const res = await fetch("/api/voice/ensure", {
    method: "POST",
    headers: {
      "X-AZARK-Requested-With": "AzarkStudioBFF",
    },
    credentials: "same-origin",
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail =
      typeof errBody?.error === "string"
        ? errBody.error
        : typeof errBody?.detail === "string"
          ? errBody.detail
          : `Voice engine wake failed (HTTP ${res.status})`;
    throw new Error(detail);
  }

  return (await res.json()) as VoiceStatusResponse;
}

export async function transcribeVoiceAudio(
  audioBlob: Blob,
  opts?: { language?: "auto" | "fa" | "en"; filename?: string }
): Promise<VoiceTranscribeResponse> {
  const form = new FormData();
  const ext = audioBlob.type.includes("ogg")
    ? "ogg"
    : audioBlob.type.includes("wav")
      ? "wav"
      : "webm";
  form.append("file", audioBlob, opts?.filename || `recording.${ext}`);
  if (opts?.language && opts.language !== "auto") {
    form.append("language", opts.language);
  }

  const res = await fetch("/api/voice/transcribe", {
    method: "POST",
    headers: {
      Accept: "application/json",
      "X-AZARK-Requested-With": "AzarkStudioBFF",
    },
    body: form,
    credentials: "same-origin",
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail =
      typeof errBody?.error === "string"
        ? errBody.error
        : typeof errBody?.detail === "string"
          ? errBody.detail
          : `Voice transcription failed (HTTP ${res.status})`;
    throw new Error(detail);
  }

  return (await res.json()) as VoiceTranscribeResponse;
}

export async function synthesizeVoiceSpeech(
  text: string,
  opts?: {
    language?: "auto" | "fa" | "en";
    provider?: "auto" | "elevenlabs" | "local";
    speed?: number;
  }
): Promise<SynthesizedSpeechResult> {
  const res = await fetch("/api/voice/speak", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-AZARK-Requested-With": "AzarkStudioBFF",
    },
    body: JSON.stringify({
      text,
      language: opts?.language || "auto",
      provider: opts?.provider || "auto",
      response_format: "wav",
      speed: opts?.speed ?? 1.0,
    }),
    credentials: "same-origin",
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail =
      typeof errBody?.error === "string"
        ? errBody.error
        : typeof errBody?.detail === "string"
          ? errBody.detail
          : `Speech synthesis failed (HTTP ${res.status})`;
    throw new Error(detail);
  }

  const blob = await res.blob();
  return {
    blob,
    model: res.headers.get("x-azark-voice-model") || "",
    lang: res.headers.get("x-azark-voice-lang") || "auto",
    provider: res.headers.get("x-azark-voice-provider") || "speaches",
    fallback: res.headers.get("x-azark-voice-fallback") || "",
  };
}
