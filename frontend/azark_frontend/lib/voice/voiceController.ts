"use client";

import { useSyncExternalStore } from "react";
import { synthesizeVoiceSpeech } from "@/services/voiceApi";

export type VoicePlaybackStatus = "idle" | "synthesizing" | "speaking" | "error";

export interface VoicePlaybackSnapshot {
  status: VoicePlaybackStatus;
  sourceId: string | null;
  provider: string;
  model: string;
  lang: string;
  speed: number;
  elapsedSec: number;
  durationSec: number;
  energy: number;
  levels: number[];
  previewText: string;
  error: string | null;
}

const BAR_COUNT = 24;
const EMPTY_LEVELS: number[] = Array.from({ length: BAR_COUNT }, () => 0.06);

export function stripVoiceNoise(rawText: string): string {
  let text = (rawText || "")
    // Drop grounded memory sections and structured trace excerpts
    .replace(/مستندات مرتبط از حافظه پروژه[\s\S]*$/gim, "")
    .replace(/Related project-memory documents[\s\S]*$/gim, "")
    .replace(/^\[(?:promoted_memory|qdrant|neo4j|code_ast|kiwix)[\s\S]*$/gim, "")
    .replace(/^(?:Verification:|\[VERIFIED\]:|\[RUNTIME (?:ERROR|DIAGNOSTIC)\]:).*$/gim, "")
    .replace(/^Grounded (?:project )?memory[\s\S]*$/gim, "")
    // Strip fenced code blocks, inline backticks, and raw JSON blocks
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`[^`]*`/g, " ")
    .replace(/\{[\s\S]*?\}/g, (match) => (match.includes(":") && match.includes('"') ? " " : match))
    // Strip URLs, API paths, and file paths
    .replace(/https?:\/\/\S+/gi, " ")
    .replace(/\/api\/v\d+\/[^\s),;]+/gi, " ")
    .replace(/(?:^|\s)(?:[A-Za-z]:\\|\/)?(?:[\w.-]+[/\\]){2,}[\w.-]+/g, " ")
    // Strip markdown formatting noise
    .replace(/^[#>*\-\s]+/gm, "")
    .replace(/[*_|~]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();

  // When speech is predominantly Persian/Arabic script, strip residual Latin-only
  // technical tokens (API fragments, English labels) so Persian TTS stays natural.
  const persianCount = (text.match(/[\u0600-\u06FF]/g) || []).length;
  const latinCount = (text.match(/[A-Za-z]/g) || []).length;
  if (persianCount >= 12 && persianCount >= latinCount) {
    text = text
      .replace(/[A-Za-z][A-Za-z0-9._:/\-]{2,}/g, " ")
      .replace(/\(\s*\)/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }
  return text;
}

function makePreview(text: string, maxLen = 96): string {
  const clean = stripVoiceNoise(text);
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, maxLen).trimEnd()}…`;
}

class AzarkVoiceController {
  private snapshot: VoicePlaybackSnapshot = {
    status: "idle",
    sourceId: null,
    provider: "speaches",
    model: "",
    lang: "auto",
    speed: 1.0,
    elapsedSec: 0,
    durationSec: 0,
    energy: 0,
    levels: EMPTY_LEVELS,
    previewText: "",
    error: null,
  };

  private listeners = new Set<() => void>();
  private audio: HTMLAudioElement | null = null;
  private audioUrl: string | null = null;
  private audioCtx: AudioContext | null = null;
  private sourceNode: MediaElementAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private freqData: Uint8Array<ArrayBuffer> | null = null;
  private rafId: number | null = null;
  private reqToken = 0;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): VoicePlaybackSnapshot => this.snapshot;

  private emit(patch: Partial<VoicePlaybackSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch };
    for (const listener of this.listeners) {
      listener();
    }
  }

  private teardownAudio() {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    try {
      this.sourceNode?.disconnect();
    } catch {
      // Ignore disconnect errors on already-closed nodes
    }
    try {
      this.analyser?.disconnect();
    } catch {
      // Ignore disconnect errors on already-closed nodes
    }
    this.sourceNode = null;
    this.analyser = null;
    this.freqData = null;

    if (this.audio) {
      this.audio.onended = null;
      this.audio.onerror = null;
      this.audio.onloadedmetadata = null;
      this.audio.pause();
      this.audio.removeAttribute("src");
      this.audio.load();
      this.audio = null;
    }

    if (this.audioUrl) {
      URL.revokeObjectURL(this.audioUrl);
      this.audioUrl = null;
    }
  }

  private ensureAudioContext(): AudioContext | null {
    if (typeof window === "undefined") return null;
    if (this.audioCtx && this.audioCtx.state !== "closed") {
      return this.audioCtx;
    }
    const Ctor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return null;
    try {
      this.audioCtx = new Ctor();
      return this.audioCtx;
    } catch {
      return null;
    }
  }

  private startVisualLoop(token: number) {
    const tick = () => {
      if (token !== this.reqToken || !this.audio || this.audio.paused) {
        return;
      }

      const half = BAR_COUNT / 2;
      const levels = new Array<number>(BAR_COUNT).fill(0.06);
      let energy = 0;

      if (this.analyser && this.freqData) {
        this.analyser.getByteFrequencyData(this.freqData);
        // Focus on speech-dominant frequency bins
        const binStart = 1;
        const binSpan = Math.min(24, Math.max(half, this.freqData.length - binStart));
        let sum = 0;

        for (let i = 0; i < half; i++) {
          const idx = binStart + Math.floor((i / half) * binSpan);
          const raw = (this.freqData[idx] ?? 0) / 255;
          // Shape quieter consonants so the matrix and waveform stay expressive
          const shaped = Math.min(1, Math.max(0.06, Math.pow(raw, 0.76)));
          levels[half - 1 - i] = shaped;
          levels[half + i] = shaped;
          sum += raw;
        }
        energy = Math.min(1, sum / half);
      } else {
        const t = performance.now() / 170;
        for (let i = 0; i < half; i++) {
          const val = Math.min(0.85, Math.max(0.08, 0.25 + 0.35 * Math.abs(Math.sin(t + i * 0.6))));
          levels[half - 1 - i] = val;
          levels[half + i] = val;
        }
        energy = 0.32;
      }

      this.emit({
        energy,
        levels,
        elapsedSec: Number.isFinite(this.audio.currentTime) ? this.audio.currentTime : 0,
        durationSec:
          Number.isFinite(this.audio.duration) && this.audio.duration > 0
            ? this.audio.duration
            : this.snapshot.durationSec,
      });

      this.rafId = requestAnimationFrame(tick);
    };

    this.rafId = requestAnimationFrame(tick);
  }

  setSpeed(nextSpeed: number) {
    const clamped = Math.min(2.0, Math.max(0.5, nextSpeed));
    if (this.audio) {
      this.audio.playbackRate = clamped;
    }
    this.emit({ speed: clamped });
  }

  cycleSpeed(): number {
    const steps = [1.0, 1.25, 1.5];
    const currentIdx = steps.findIndex((s) => Math.abs(s - this.snapshot.speed) < 0.05);
    const next = steps[(currentIdx + 1) % steps.length] ?? 1.0;
    this.setSpeed(next);
    return next;
  }

  stop() {
    this.reqToken += 1;
    this.teardownAudio();
    this.emit({
      status: "idle",
      sourceId: null,
      elapsedSec: 0,
      durationSec: 0,
      energy: 0,
      levels: EMPTY_LEVELS,
      error: null,
    });
  }

  async speak(
    rawText: string,
    opts?: {
      sourceId?: string;
      language?: "auto" | "fa" | "en";
      provider?: "auto" | "elevenlabs" | "local";
      speed?: number;
    }
  ): Promise<boolean> {
    const cleaned = stripVoiceNoise(rawText);
    if (!cleaned) {
      return false;
    }

    const token = ++this.reqToken;
    const sourceId = opts?.sourceId || `voice-${token}`;
    const targetSpeed = opts?.speed ?? this.snapshot.speed;

    this.teardownAudio();
    this.emit({
      status: "synthesizing",
      sourceId,
      provider: opts?.provider === "elevenlabs" ? "elevenlabs" : "speaches",
      model: "",
      lang: opts?.language || "auto",
      speed: targetSpeed,
      elapsedSec: 0,
      durationSec: 0,
      energy: 0,
      levels: EMPTY_LEVELS,
      previewText: makePreview(cleaned),
      error: null,
    });

    try {
      const { blob, model, lang, provider } = await synthesizeVoiceSpeech(cleaned, {
        language: opts?.language || "auto",
        provider: opts?.provider || "auto",
        speed: 1.0,
      });

      if (token !== this.reqToken) {
        return false;
      }

      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.preload = "auto";
      audio.playbackRate = targetSpeed;

      this.audio = audio;
      this.audioUrl = url;

      // Wire Web Audio AnalyserNode for true frequency-reactive visualization
      const ctx = this.ensureAudioContext();
      if (ctx) {
        try {
          if (ctx.state === "suspended") {
            await ctx.resume();
          }
          const sourceNode = ctx.createMediaElementSource(audio);
          const analyser = ctx.createAnalyser();
          analyser.fftSize = 128;
          analyser.smoothingTimeConstant = 0.74;
          sourceNode.connect(analyser);
          analyser.connect(ctx.destination);
          this.sourceNode = sourceNode;
          this.analyser = analyser;
          this.freqData = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
        } catch {
          this.sourceNode = null;
          this.analyser = null;
          this.freqData = null;
        }
      }

      audio.onloadedmetadata = () => {
        if (token !== this.reqToken) return;
        this.emit({
          durationSec: Number.isFinite(audio.duration) ? audio.duration : 0,
        });
      };

      audio.onended = () => {
        if (token !== this.reqToken) return;
        this.teardownAudio();
        this.emit({
          status: "idle",
          sourceId: null,
          elapsedSec: 0,
          durationSec: 0,
          energy: 0,
          levels: EMPTY_LEVELS,
        });
      };

      audio.onerror = () => {
        if (token !== this.reqToken) return;
        this.teardownAudio();
        this.emit({
          status: "error",
          sourceId: null,
          energy: 0,
          levels: EMPTY_LEVELS,
          error: "Audio playback failed in browser.",
        });
      };

      await audio.play();
      if (token !== this.reqToken) {
        this.teardownAudio();
        return false;
      }

      this.emit({
        status: "speaking",
        provider,
        model,
        lang,
        speed: targetSpeed,
      });
      this.startVisualLoop(token);
      return true;
    } catch (err) {
      if (token !== this.reqToken) return false;
      const msg = err instanceof Error ? err.message : "Speech synthesis failed.";
      this.teardownAudio();
      this.emit({
        status: "error",
        sourceId: null,
        energy: 0,
        levels: EMPTY_LEVELS,
        error: msg,
      });
      throw err;
    }
  }

  async toggleSpeak(
    rawText: string,
    opts: { sourceId: string; language?: "auto" | "fa" | "en" }
  ): Promise<boolean> {
    if (
      this.snapshot.sourceId === opts.sourceId &&
      (this.snapshot.status === "speaking" || this.snapshot.status === "synthesizing")
    ) {
      this.stop();
      return false;
    }
    return this.speak(rawText, opts);
  }
}

export const voiceController = new AzarkVoiceController();

export function useVoicePlayback(): VoicePlaybackSnapshot {
  return useSyncExternalStore(
    voiceController.subscribe,
    voiceController.getSnapshot,
    voiceController.getSnapshot
  );
}
