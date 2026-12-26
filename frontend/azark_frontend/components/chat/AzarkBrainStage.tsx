"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  Activity,
  AudioLines,
  CheckCircle2,
  Keyboard,
  Loader2,
  MessageSquareText,
  Mic,
  RotateCcw,
  Send,
  Square,
  Volume2,
  X,
} from "lucide-react";
import { ensureVoiceEngine, transcribeVoiceAudio, type VoiceStatusResponse } from "@/services/voiceApi";
import { getVoiceStatusCopy } from "@/lib/ui/chatCopy";
import { useVoicePlayback, voiceController } from "@/lib/voice/voiceController";
import { cn } from "@/lib/ui/cn";
import { TextShimmer } from "@/components/ui/motion-primitives";

export interface AzarkBrainStageProps {
  locale: string;
  wsConnected: boolean;
  isThinking: boolean;
  liveStep?: { stage: string; detail: string } | null;
  voiceStatus: VoiceStatusResponse | null;
  lastUserText: string;
  lastAssistantText: string;
  onSendVoiceCommand: (instruction: string) => Promise<void>;
  onSwitchToChat: () => void;
}

type BrainPhase = "idle" | "listening" | "transcribing" | "thinking" | "synthesizing" | "speaking";

interface LatticeNode {
  x: number;
  y: number;
  z: number;
  band: number;
  phaseOffset: number;
}

function formatTimer(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function cleanCaption(raw: string): string {
  return (raw || "")
    .replace(/مستندات مرتبط از حافظه پروژه[\s\S]*$/gim, "")
    .replace(/^\[promoted_memory[\s\S]*$/gim, "")
    .replace(/^(?:Verification:|\[VERIFIED\]:|\[RUNTIME (?:ERROR|DIAGNOSTIC)\]:).*$/gim, "")
    .replace(/^Grounded Memory[\s\S]*$/gim, "")
    .replace(/```[\s\S]*?```/g, " [code] ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/(^|\s)#+\s+/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

function buildFibonacciSphere(count: number, bands: number): {
  nodes: LatticeNode[];
  edges: Array<[number, number]>;
} {
  const nodes: LatticeNode[] = [];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));

  for (let i = 0; i < count; i++) {
    const y = 1 - (i / Math.max(1, count - 1)) * 2;
    const radiusAtY = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * i;
    const x = Math.cos(theta) * radiusAtY;
    const z = Math.sin(theta) * radiusAtY;
    const normalizedLat = (y + 1) * 0.5;
    nodes.push({
      x,
      y,
      z,
      band: Math.min(bands - 1, Math.floor(normalizedLat * bands)),
      phaseOffset: theta * 0.5,
    });
  }

  // Precompute short synaptic edges once so per-frame drawing remains O(E)
  const edges: Array<[number, number]> = [];
  const maxDistSq = 0.305 * 0.305;
  for (let i = 0; i < count; i++) {
    const a = nodes[i];
    if (!a) continue;
    let degree = 0;
    for (let j = i + 1; j < count; j++) {
      const b = nodes[j];
      if (!b) continue;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const dz = a.z - b.z;
      if (dx * dx + dy * dy + dz * dz <= maxDistSq) {
        edges.push([i, j]);
        degree += 1;
        if (degree >= 3) break;
      }
    }
  }

  return { nodes, edges };
}

export default function AzarkBrainStage({
  locale,
  wsConnected,
  isThinking,
  liveStep,
  voiceStatus,
  lastUserText,
  lastAssistantText,
  onSendVoiceCommand,
  onSwitchToChat,
}: AzarkBrainStageProps) {
  const isFa = locale === "fa";
  const playback = useVoicePlayback();

  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [isWakingVoice, setIsWakingVoice] = useState(false);
  const [localVoiceReady, setLocalVoiceReady] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [sttLang, setSttLang] = useState<"auto" | "fa" | "en">("auto");
  const [showQuickInput, setShowQuickInput] = useState(false);
  const [quickPrompt, setQuickPrompt] = useState("");
  const [lastSpokenPrompt, setLastSpokenPrompt] = useState("");
  const [voiceError, setVoiceError] = useState<string | null>(null);

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const quickInputRef = useRef<HTMLInputElement | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const discardRef = useRef(false);
  const mountedRef = useRef(true);

  // Audio-reactive refs read directly by the 60fps canvas loop without React re-renders
  const micCtxRef = useRef<AudioContext | null>(null);
  const micAnalyserRef = useRef<AnalyserNode | null>(null);
  const micFreqRef = useRef<Uint8Array<ArrayBuffer> | null>(null);
  const playbackLevelsRef = useRef<number[]>(playback.levels);
  const playbackEnergyRef = useRef<number>(playback.energy);
  const phaseRef = useRef<BrainPhase>("idle");

  const phase: BrainPhase = isRecording
    ? "listening"
    : isTranscribing
      ? "transcribing"
      : isThinking
        ? "thinking"
        : playback.status === "synthesizing"
          ? "synthesizing"
          : playback.status === "speaking"
            ? "speaking"
            : "idle";

  useEffect(() => {
    phaseRef.current = phase;
  }, [phase]);

  useEffect(() => {
    playbackLevelsRef.current = playback.levels;
    playbackEnergyRef.current = playback.energy;
  }, [playback.levels, playback.energy]);

  useEffect(() => {
    if (showQuickInput) {
      quickInputRef.current?.focus();
    }
  }, [showQuickInput]);

  const stopMicAnalysis = useCallback(() => {
    micAnalyserRef.current = null;
    micFreqRef.current = null;
    if (micCtxRef.current) {
      void micCtxRef.current.close().catch(() => {});
      micCtxRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current) clearInterval(timerRef.current);
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
      stopMicAnalysis();
    };
  }, [stopMicAnalysis]);

  const cancelListening = useCallback(() => {
    discardRef.current = true;
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    stopMicAnalysis();
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    }
    mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    mediaStreamRef.current = null;
    setIsRecording(false);
    setRecordingSeconds(0);
  }, [stopMicAnalysis]);

  const startListening = useCallback(async () => {
    setVoiceError(null);

    // Lazy on-demand wake: first Speak press starts the local voice engine
    // (serialized server-side) instead of failing at transcribe time.
    if (!voiceStatus?.stt_ready && !localVoiceReady && voiceStatus?.voice_autostart_enabled !== false) {
      setIsWakingVoice(true);
      try {
        const ensured = await ensureVoiceEngine();
        if (mountedRef.current && ensured.stt_ready) {
          setLocalVoiceReady(true);
        }
      } catch {
        // Non-fatal: recording can still proceed; the transcribe endpoint
        // retries the serialized wake server-side before transcribing.
      } finally {
        if (mountedRef.current) setIsWakingVoice(false);
      }
    }
    // Interrupt active assistant playback immediately (barge-in)
    if (playback.status === "speaking" || playback.status === "synthesizing") {
      voiceController.stop();
    }

    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      const msg = isFa
        ? "مرورگر از دسترسی به میکروفون پشتیبانی نمی‌کند."
        : "Microphone access is unavailable in this browser.";
      setVoiceError(msg);
      toast.error(msg);
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      audioChunksRef.current = [];
      discardRef.current = false;

      // Attach live Web Audio AnalyserNode to deform the 3D particle lattice with real mic energy
      try {
        const AudioCtx =
          window.AudioContext ||
          (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (AudioCtx) {
          const ctx = new AudioCtx();
          const source = ctx.createMediaStreamSource(stream);
          const analyser = ctx.createAnalyser();
          analyser.fftSize = 256;
          analyser.smoothingTimeConstant = 0.74;
          source.connect(analyser);
          micCtxRef.current = ctx;
          micAnalyserRef.current = analyser;
          micFreqRef.current = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
        }
      } catch {
        stopMicAnalysis();
      }

      const preferredTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
      const mimeType =
        typeof MediaRecorder !== "undefined"
          ? preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || ""
          : "";

      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (ev: BlobEvent) => {
        if (ev.data && ev.data.size > 0) {
          audioChunksRef.current.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        stopMicAnalysis();
        mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
        mediaStreamRef.current = null;
        const chunks = audioChunksRef.current;
        audioChunksRef.current = [];

        if (discardRef.current) {
          discardRef.current = false;
          return;
        }
        if (!chunks.length) return;

        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        if (blob.size < 256) return;

        if (mountedRef.current) setIsTranscribing(true);
        let transcribedText = "";
        let hadError = false;
        try {
          const result = await transcribeVoiceAudio(blob, { language: sttLang });
          transcribedText = (result.text || "").trim();
        } catch (err) {
          hadError = true;
          if (mountedRef.current) {
            const msg =
              err instanceof Error
                ? err.message
                : isFa
                  ? "خطا در تبدیل گفتار به متن (Whisper)"
                  : "Speech-to-text failed";
            setVoiceError(msg);
            toast.error(msg);
          }
        } finally {
          if (mountedRef.current) setIsTranscribing(false);
        }

        if (mountedRef.current && transcribedText) {
          setLastSpokenPrompt(transcribedText);
          await onSendVoiceCommand(transcribedText);
        } else if (mountedRef.current && !hadError) {
          toast.info(isFa ? "صدایی تشخیص داده نشد؛ دوباره امتحان کن." : "No speech detected.");
        }
      };

      recorder.start(250);
      setRecordingSeconds(0);
      setIsRecording(true);
      timerRef.current = setInterval(() => {
        if (mountedRef.current) setRecordingSeconds((s) => s + 1);
      }, 1000);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : isFa
            ? "دسترسی به میکروفون رد شد."
            : "Microphone permission denied.";
      setVoiceError(msg);
      toast.error(msg);
    }
  }, [
    isFa,
    localVoiceReady,
    onSendVoiceCommand,
    playback.status,
    stopMicAnalysis,
    sttLang,
    voiceStatus?.stt_ready,
    voiceStatus?.voice_autostart_enabled,
  ]);

  const stopListeningAndSend = useCallback(() => {
    discardRef.current = false;
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    stopMicAnalysis();
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    }
    setIsRecording(false);
  }, [stopMicAnalysis]);

  const handleCoreClick = useCallback(() => {
    if (isTranscribing || isThinking || isWakingVoice) return;
    if (isRecording) {
      stopListeningAndSend();
      return;
    }
    void startListening();
  }, [isRecording, isThinking, isTranscribing, isWakingVoice, startListening, stopListeningAndSend]);

  const handleVoiceCheck = useCallback(async () => {
    const sample = isFa
      ? "سلام! هسته صوتی آزارک فعال و آماده دریافت فرمان شماست."
      : "AZARK Brain voice core is online and ready for your command.";
    try {
      await voiceController.speak(sample, {
        sourceId: `azark-brain-check-${Date.now()}`,
        language: isFa ? "fa" : "en",
      });
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : isFa
            ? "موتور صوتی پاسخ نداد."
            : "Voice engine did not respond."
      );
    }
  }, [isFa]);

  const handleReplayLast = useCallback(async () => {
    const text = cleanCaption(lastAssistantText);
    if (!text) {
      await handleVoiceCheck();
      return;
    }
    try {
      await voiceController.toggleSpeak(text, {
        sourceId: "azark-brain-last-reply",
        language: "auto",
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Speech playback failed.");
    }
  }, [handleVoiceCheck, lastAssistantText]);

  const handleQuickSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = quickPrompt.trim();
    if (!text || isThinking || isTranscribing) return;
    setQuickPrompt("");
    setLastSpokenPrompt(text);
    await onSendVoiceCommand(text);
  };

  // Space to talk/stop (outside inputs) and Escape to cancel recording or close quick input
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      const target = ev.target as HTMLElement | null;
      const inInput =
        target?.tagName === "INPUT" || target?.tagName === "TEXTAREA" || target?.isContentEditable;
      if (ev.key === "Escape") {
        if (isRecording) {
          ev.preventDefault();
          cancelListening();
          return;
        }
        if (showQuickInput) {
          setShowQuickInput(false);
        }
        return;
      }
      if (ev.code === "Space" && !inInput && !ev.repeat) {
        ev.preventDefault();
        handleCoreClick();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cancelListening, handleCoreClick, isRecording, showQuickInput]);

  // Adaptive 30/60fps HiDPI 3D Perspective Neural Particle Core (Zero WebGL / Zero VRAM)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const size = 600;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = size * dpr;
    canvas.height = size * dpr;

    const bandCount = 24;
    const { nodes, edges } = buildFibonacciSphere(280, bandCount);
    const bandLevels = new Float32Array(bandCount);
    const projectedX = new Float32Array(nodes.length);
    const projectedY = new Float32Array(nodes.length);
    const projectedZ = new Float32Array(nodes.length);
    const projectedScale = new Float32Array(nodes.length);
    const nodeIntensity = new Float32Array(nodes.length);
    const drawOrder = Array.from({ length: nodes.length }, (_, idx) => idx);

    let rafId: number | null = null;
    let smoothedEnergy = 0;
    let rotY = 0;
    let lastRenderTs = 0;
    let lastPhysicsTs = performance.now();

    const draw = (now: number) => {
      if (document.hidden) {
        rafId = null;
        return;
      }

      const curPhase = phaseRef.current;
      // Throttle idle standby to ~30fps to cut CPU usage in half; unlock full 60fps when active
      const minFrameMs = curPhase === "idle" ? 32 : 0;
      if (minFrameMs > 0 && now - lastRenderTs < minFrameMs) {
        rafId = requestAnimationFrame(draw);
        return;
      }
      lastRenderTs = now;

      const dt = Math.min(0.05, Math.max(0.001, (now - lastPhysicsTs) * 0.001));
      lastPhysicsTs = now;
      const t = now * 0.001;

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, size, size);

      const cx = size / 2;
      const cy = size / 2;

      // Quiet Luxury chromatic mapping per phase
      const primaryRgb =
        curPhase === "listening"
          ? "248, 113, 113"
          : curPhase === "thinking" || curPhase === "transcribing" || curPhase === "synthesizing"
            ? "56, 189, 248"
            : "52, 211, 153";
      const accentRgb =
        curPhase === "listening"
          ? "252, 165, 165"
          : curPhase === "speaking"
            ? "237, 237, 239"
            : "148, 163, 184";

      // Update frequency bands from live mic or live assistant playback
      let targetEnergy = 0.08 + 0.04 * Math.sin(t * 1.4);

      if (curPhase === "listening" && micAnalyserRef.current && micFreqRef.current) {
        micAnalyserRef.current.getByteFrequencyData(micFreqRef.current);
        const bins = micFreqRef.current;
        const span = Math.min(36, bins.length - 1);
        let sum = 0;
        for (let b = 0; b < bandCount; b++) {
          const idx = 1 + Math.floor((b / bandCount) * span);
          const v = Math.pow((bins[idx] ?? 0) / 255, 0.76);
          bandLevels[b] += (v - bandLevels[b]) * 0.34;
          sum += v;
        }
        targetEnergy = Math.min(1, (sum / bandCount) * 1.75);
      } else if (curPhase === "speaking") {
        const src = playbackLevelsRef.current;
        const srcLen = Math.max(1, src.length);
        for (let b = 0; b < bandCount; b++) {
          const v = src[Math.floor((b / bandCount) * srcLen) % srcLen] ?? 0.08;
          bandLevels[b] += (v - bandLevels[b]) * 0.36;
        }
        targetEnergy = Math.max(0.16, playbackEnergyRef.current * 1.35);
      } else if (curPhase === "thinking" || curPhase === "transcribing" || curPhase === "synthesizing") {
        for (let b = 0; b < bandCount; b++) {
          const wave = Math.pow(0.5 + 0.5 * Math.sin(b * 0.38 - t * 5.2), 2.4);
          const v = 0.14 + wave * 0.68;
          bandLevels[b] += (v - bandLevels[b]) * 0.24;
        }
        targetEnergy = 0.36 + 0.12 * Math.sin(t * 3.8);
      } else {
        for (let b = 0; b < bandCount; b++) {
          const v = 0.06 + 0.05 * Math.sin(t * 1.2 + b * 0.35);
          bandLevels[b] += (v - bandLevels[b]) * 0.12;
        }
      }

      smoothedEnergy += (targetEnergy - smoothedEnergy) * 0.16;

      // Spin speed scales organically with cognitive/acoustic activity
      const spinRate =
        curPhase === "thinking" || curPhase === "transcribing"
          ? 0.72
          : curPhase === "speaking" || curPhase === "listening"
            ? 0.42 + smoothedEnergy * 0.45
            : 0.15;
      rotY += dt * spinRate;
      const rotX = 0.28 + Math.sin(t * 0.45) * 0.14;

      const cosY = Math.cos(rotY);
      const sinY = Math.sin(rotY);
      const cosX = Math.cos(rotX);
      const sinX = Math.sin(rotX);

      // 1) Atmospheric core glow scaled cleanly inside 600px canvas
      const haloR = 268 + smoothedEnergy * 24;
      const halo = ctx.createRadialGradient(cx, cy, 28, cx, cy, haloR);
      halo.addColorStop(0, `rgba(${primaryRgb}, ${(0.15 + smoothedEnergy * 0.15).toFixed(3)})`);
      halo.addColorStop(0.55, `rgba(${primaryRgb}, ${(0.04 + smoothedEnergy * 0.045).toFixed(3)})`);
      halo.addColorStop(1, "rgba(10, 10, 12, 0)");
      ctx.fillStyle = halo;
      ctx.beginPath();
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
      ctx.fill();

      // 2) Dual hairline orbital rings for larger quiet-luxury framing
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(Math.sin(t * 0.3) * 0.12 - 0.18);
      ctx.strokeStyle = `rgba(${primaryRgb}, ${(0.18 + smoothedEnergy * 0.22).toFixed(3)})`;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.ellipse(0, 0, 260 + smoothedEnergy * 14, 68 + smoothedEnergy * 8, 0, 0, Math.PI * 2);
      ctx.stroke();

      ctx.rotate(0.42 - Math.cos(t * 0.22) * 0.08);
      ctx.strokeStyle = `rgba(${primaryRgb}, ${(0.09 + smoothedEnergy * 0.12).toFixed(3)})`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.ellipse(0, 0, 240 + smoothedEnergy * 12, 54 + smoothedEnergy * 6, 0, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // 3) Transform and project 3D Fibonacci neural nodes (larger visual presence)
      const baseRadius = 202 + smoothedEnergy * 15;
      const displacementAmp =
        curPhase === "speaking" || curPhase === "listening"
          ? 38
          : curPhase === "thinking" || curPhase === "transcribing"
            ? 22
            : 9;
      const fov = 600;

      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        if (!n) continue;
        const bVal = bandLevels[n.band] ?? 0.08;
        const ripple =
          curPhase === "speaking" || curPhase === "listening"
            ? Math.sin(t * 6.0 + n.phaseOffset) * 0.25 + 0.75
            : 1;
        const r = baseRadius + bVal * displacementAmp * ripple;

        const rx = n.x * r;
        const ry = n.y * r;
        const rz = n.z * r;

        const x1 = rx * cosY - rz * sinY;
        const z1 = rx * sinY + rz * cosY;
        const y2 = ry * cosX - z1 * sinX;
        const z2 = ry * sinX + z1 * cosX;

        const persp = fov / (fov + z2 + 170);
        projectedX[i] = cx + x1 * persp;
        projectedY[i] = cy + y2 * persp;
        projectedZ[i] = z2;
        projectedScale[i] = persp;
        nodeIntensity[i] = bVal;
      }

      // 4) Draw subtle synaptic filaments between neighbor nodes
      ctx.lineWidth = 1.0;
      for (let e = 0; e < edges.length; e++) {
        const pair = edges[e];
        if (!pair) continue;
        const i = pair[0];
        const j = pair[1];
        const avgZ = ((projectedZ[i] ?? 0) + (projectedZ[j] ?? 0)) * 0.5;
        const depthNorm = Math.max(0, Math.min(1, (230 - avgZ) / 460));
        if (depthNorm < 0.2) continue;

        const avgEnergy = ((nodeIntensity[i] ?? 0) + (nodeIntensity[j] ?? 0)) * 0.5;
        const alpha = depthNorm * (0.08 + avgEnergy * 0.28);
        ctx.strokeStyle = `rgba(${primaryRgb}, ${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(projectedX[i] ?? cx, projectedY[i] ?? cy);
        ctx.lineTo(projectedX[j] ?? cx, projectedY[j] ?? cy);
        ctx.stroke();
      }

      // 5) Depth-sort and render crisp neural nodes (back to front)
      drawOrder.sort((a, b) => (projectedZ[b] ?? 0) - (projectedZ[a] ?? 0));
      for (let k = 0; k < drawOrder.length; k++) {
        const idx = drawOrder[k];
        if (idx === undefined) continue;
        const z = projectedZ[idx] ?? 0;
        const depthNorm = Math.max(0, Math.min(1, (235 - z) / 470));
        const val = nodeIntensity[idx] ?? 0.08;
        const pScale = projectedScale[idx] ?? 1;
        const dotR = Math.max(1.35, (1.7 + val * 2.9) * pScale * (0.6 + depthNorm * 0.65));
        const alpha = Math.min(0.95, (0.18 + depthNorm * 0.64) * (0.65 + val * 0.5));

        ctx.fillStyle =
          val > 0.58 && depthNorm > 0.65
            ? `rgba(${accentRgb}, ${alpha.toFixed(3)})`
            : `rgba(${primaryRgb}, ${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(projectedX[idx] ?? cx, projectedY[idx] ?? cy, dotR, 0, Math.PI * 2);
        ctx.fill();
      }

      rafId = requestAnimationFrame(draw);
    };

    const startLoop = () => {
      if (rafId === null && !document.hidden) {
        lastPhysicsTs = performance.now();
        rafId = requestAnimationFrame(draw);
      }
    };

    const onVisibilityChange = () => {
      if (document.hidden) {
        if (rafId !== null) {
          cancelAnimationFrame(rafId);
          rafId = null;
        }
      } else {
        startLoop();
      }
    };

    document.addEventListener("visibilitychange", onVisibilityChange);
    startLoop();
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      if (rafId !== null) cancelAnimationFrame(rafId);
    };
  }, []);

  const voiceCopy = getVoiceStatusCopy(locale);
  const effectiveSttReady = Boolean(voiceStatus?.stt_ready) || localVoiceReady;
  const voiceStandbyAutoWake =
    !effectiveSttReady && Boolean(voiceStatus?.voice_autostart_enabled);

  const statusLabel = (() => {
    if (isWakingVoice) return voiceCopy.waking;
    switch (phase) {
      case "listening":
        return isFa ? "در حال شنیدن" : "Listening";
      case "transcribing":
        return isFa ? "در حال پردازش گفتار" : "Transcribing";
      case "thinking":
        return isFa ? "در حال تحلیل و اجرا" : "Reasoning";
      case "synthesizing":
        return isFa ? "در حال آماده‌سازی صدا" : "Synthesizing";
      case "speaking":
        return isFa ? "در حال پاسخ صوتی" : "Speaking";
      default:
        return isFa ? "آماده فرمان" : "Standby";
    }
  })();

  const rawCaption = cleanCaption(playback.previewText || lastAssistantText);
  // Keep voice subtitles crisp: hide stale replies during new turns and trim long raw dumps
  const activeCaption = (() => {
    if (phase === "listening" || phase === "transcribing" || phase === "thinking" || phase === "synthesizing") {
      return "";
    }
    if (!rawCaption) return "";
    const compact = rawCaption.replace(/[•▪◦]/g, "·").replace(/\s+/g, " ").trim();
    if (compact.length <= 160) return compact;
    const cut = compact.slice(0, 160);
    const lastSpace = cut.lastIndexOf(" ");
    return `${(lastSpace > 90 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
  })();
  const shownUserPrompt =
    phase === "listening" ? "" : (lastSpokenPrompt || lastUserText || "").trim();

  const phaseDotClass =
    phase === "listening"
      ? "bg-accent-danger"
      : phase === "thinking" || phase === "transcribing" || phase === "synthesizing"
        ? "bg-primary animate-pulse"
        : "bg-primary";

  const providerBadge =
    playback.provider === "elevenlabs"
      ? "ELEVENLABS"
      : playback.provider === "edge-neural"
        ? "NEURAL FA"
        : "LOCAL";

  return (
    <div className="relative flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas text-foreground">
      {/* Minimalist Top Chrome */}
      <header className="relative z-10 flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-3 py-2">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-primary/30 bg-surface text-primary">
            <AudioLines className="h-3.5 w-3.5" />
          </span>
          <div className="flex min-w-0 items-center gap-2.5">
            <h2 className="truncate font-mono text-xs font-semibold tracking-[0.14em] uppercase text-foreground">
              {isFa ? "هسته صوتی آزارک" : "AZARK BRAIN"}
            </h2>
            <span className="inline-flex min-h-8 items-center gap-1.5 rounded-full border border-border-subtle bg-surface px-2 py-0.5 font-mono text-[10px] text-ink-secondary">
              {isWakingVoice ? (
                <Loader2 className="h-3 w-3 animate-spin text-primary" aria-hidden="true" />
              ) : effectiveSttReady ? (
                <CheckCircle2 className="h-3 w-3 text-primary" aria-hidden="true" />
              ) : (
                <Activity className="h-3 w-3 text-amber-accent" aria-hidden="true" />
              )}
              <span>
                {isWakingVoice
                  ? voiceCopy.waking
                  : effectiveSttReady
                    ? voiceCopy.ready
                    : voiceStandbyAutoWake
                      ? voiceCopy.standbyAutoWake
                      : voiceStatus
                        ? voiceCopy.unavailable
                        : voiceCopy.checking}
              </span>
            </span>
            {!wsConnected && (
              <span className="hidden rounded border border-amber-accent/35 bg-amber-accent/10 px-1.5 py-0.5 font-mono text-[9px] text-amber-accent @lg/workspace:inline">
                {isFa ? "اتصال استاندارد" : "REST"}
              </span>
            )}
          </div>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-1.5 font-mono text-[10px]">
          <button
            type="button"
            onClick={() =>
              setSttLang((prev) => (prev === "auto" ? "fa" : prev === "fa" ? "en" : "auto"))
            }
            title={isFa ? "زبان تشخیص گفتار (FA/EN)" : "Speech recognition language (FA/EN)"}
            className="min-h-11 rounded-md border border-border-subtle bg-surface px-2 text-ink-secondary transition-colors hover:border-primary/45 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
          >
            {sttLang === "auto" ? (isFa ? "فارسی / انگلیسی" : "FA/EN") : sttLang === "fa" ? (isFa ? "فارسی" : "FA") : (isFa ? "انگلیسی" : "EN")}
          </button>

          <button
            type="button"
            onClick={() => voiceController.cycleSpeed()}
            title={isFa ? "سرعت خواندن پاسخ" : "Playback speed"}
            className="min-h-11 rounded-md border border-border-subtle bg-surface px-2 text-ink-secondary transition-colors hover:border-primary/45 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary tabular-nums cursor-pointer @lg/workspace:min-h-9"
          >
            {playback.speed.toFixed(2).replace(/\.00$/, ".0")}x
          </button>

          <button
            type="button"
            onClick={() => void handleVoiceCheck()}
            disabled={isRecording || isTranscribing}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-md border border-border-subtle bg-surface px-2.5 text-ink-secondary transition-colors hover:border-primary/45 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-40 cursor-pointer @lg/workspace:min-h-9"
          >
            <Volume2 className="h-3 w-3" />
            <span className="hidden @lg/workspace:inline">{isFa ? "تست صدا" : "Test"}</span>
          </button>

          <button
            type="button"
            onClick={onSwitchToChat}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-md border border-border-strong bg-surface px-2.5 text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
          >
            <MessageSquareText className="h-3.5 w-3.5" />
            <span>{isFa ? "چت متنی" : "Chat"}</span>
          </button>
        </div>
      </header>

      <div aria-label="Session context" className="relative z-10 flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-border-subtle bg-surface-subtle px-4 py-2 font-mono text-[10px] text-ink-secondary">
        <span className="inline-flex items-center gap-1.5">
          <Activity className="h-3 w-3 text-primary" aria-hidden="true" />
          {phase === "idle" ? "Ready for command" : statusLabel}
        </span>
        <span className="inline-flex items-center gap-1.5">
          {wsConnected
            ? <CheckCircle2 className="h-3 w-3 text-primary" aria-hidden="true" />
            : <Activity className="h-3 w-3 text-amber-accent" aria-hidden="true" />}
          {wsConnected ? "Live stream connected" : "REST connection"}
        </span>
        <span className="inline-flex items-center gap-1.5">
          <Keyboard className="h-3 w-3" aria-hidden="true" />
          Space to speak · Esc to cancel
        </span>
      </div>

      {/* Open Editorial Stage: 3D Particle Core + Floating Typography */}
      <section aria-label="AZARK Brain stage and current context" className="relative z-10 flex min-h-0 flex-1 flex-col items-center justify-center gap-3.5 overflow-y-auto px-4 py-3 sm:px-6">
        {/* Interactive 3D Neural Sphere */}
        <div className="flex flex-col items-center">
          <button
            type="button"
            onClick={handleCoreClick}
            disabled={isTranscribing || isThinking}
            aria-label={
              isRecording
                ? isFa
                  ? "توقف ضبط و ارسال فرمان"
                  : "Stop recording and send command"
                : isFa
                  ? "شروع صحبت با آزارک"
                  : "Talk to AZARK Brain"
            }
            className={cn(
              "group relative flex h-[min(44vh,440px)] w-[min(44vh,440px)] sm:h-[min(52vh,520px)] sm:w-[min(52vh,520px)] @xl/workspace:h-[min(60vh,580px)] @xl/workspace:w-[min(60vh,580px)] items-center justify-center rounded-full transition-transform duration-300 focus:outline-none focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-primary motion-reduce:transition-none",
              isTranscribing || isThinking
                ? "cursor-wait"
                : "cursor-pointer hover:scale-[1.015] active:scale-[0.985]"
            )}
          >
            <canvas ref={canvasRef} className="pointer-events-none block h-full w-full" />
          </button>

          {/* Status Pill directly beneath the core */}
          <div role="status" aria-live="polite" className="-mt-2 inline-flex items-center gap-2.5 rounded-full border border-border-subtle bg-surface/90 px-4 py-1.5 font-mono text-xs text-ink-secondary shadow-md">
            <span className={cn("h-2 w-2 rounded-full", phaseDotClass)} />
            {phase === "thinking" || phase === "transcribing" || phase === "synthesizing" ? (
              <TextShimmer className="font-semibold">{statusLabel}</TextShimmer>
            ) : (
              <span className="text-foreground">{statusLabel}</span>
            )}
            {phase === "listening" && (
              <span dir="ltr" className="text-accent-danger tabular-nums">
                {formatTimer(recordingSeconds)}
              </span>
            )}
            {phase === "speaking" && (
              <span dir="ltr" className="text-primary tabular-nums">
                {formatTimer(playback.elapsedSec)}
                {playback.model ? ` · ${providerBadge}` : ""}
              </span>
            )}
          </div>
        </div>

        {/* Box-Free Editorial Subtitles */}
        <div className="flex w-full max-w-3xl flex-col items-center gap-2.5 text-center">
          {voiceError && (
            <div className="inline-flex max-w-full items-center gap-2 rounded-full border border-accent-danger/35 bg-accent-danger/10 px-3.5 py-1 font-mono text-[11px] text-accent-danger">
              <span className="truncate">{voiceError}</span>
              <button
                type="button"
                onClick={() => setVoiceError(null)}
                className="shrink-0 rounded-full p-0.5 hover:bg-accent-danger/20 cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          )}

          {shownUserPrompt && (
            <p
              dir="auto"
              style={{ unicodeBidi: "plaintext" }}
              className="line-clamp-1 max-w-2xl font-sans text-sm text-ink-muted"
            >
              “{shownUserPrompt}”
            </p>
          )}

          {phase === "thinking" && liveStep && (
            <div
              dir="ltr"
              className="inline-flex max-w-xl items-center gap-2 rounded-full border border-primary/30 bg-surface px-3 py-1 font-mono text-[11px] text-primary"
            >
              <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-primary" />
              <span className="shrink-0 font-semibold">[{liveStep.stage}]</span>
              <span className="truncate text-ink-secondary">{liveStep.detail}</span>
            </div>
          )}

          <div className="max-h-36 w-full overflow-y-auto px-3">
            <p
              dir="auto"
              style={{ unicodeBidi: "plaintext" }}
              className={cn(
                "font-sans text-base sm:text-[17px] leading-relaxed transition-colors duration-200",
                phase === "speaking" ? "text-foreground" : "text-ink-secondary"
              )}
            >
              {activeCaption ||
                (phase === "listening"
                  ? isFa
                    ? "در حال شنیدن صدای شما..."
                    : "Listening to your command..."
                  : phase === "transcribing"
                    ? isFa
                      ? "در حال تبدیل گفتار به متن..."
                      : "Transcribing speech..."
                    : phase === "thinking"
                      ? isFa
                        ? "در حال پردازش دستور روی هسته محلی..."
                        : "Processing command on local runtime..."
                      : phase === "synthesizing"
                        ? isFa
                          ? "در حال آماده‌سازی پاسخ صوتی..."
                          : "Synthesizing spoken response..."
                        : isFa
                          ? "روی هسته کلیک کن یا کلید Space را بزن تا مستقیم صحبت کنیم."
                        : "Click the core or press Space to speak directly with AZARK Brain.")}
            </p>
          </div>
        </div>
      </section>

      {/* Floating Quiet-Luxury Bottom Action Capsule */}
      <div className="relative z-10 flex shrink-0 flex-col items-center gap-2.5 px-4 pb-5 pt-2">
        {showQuickInput && (
          <form
            onSubmit={(e) => void handleQuickSubmit(e)}
            className="flex w-full max-w-xl items-center gap-2 rounded-full border border-border-strong bg-surface py-1.5 pe-1.5 ps-4 shadow-lg focus-within:ring-2 focus-within:ring-primary/25"
          >
            <input
              ref={quickInputRef}
              type="text"
              dir="auto"
              value={quickPrompt}
              onChange={(e) => setQuickPrompt(e.target.value)}
              disabled={isThinking || isTranscribing}
              placeholder={
                isFa
                  ? "دستور را تایپ کن تا آزارک با صدا پاسخ دهد..."
                  : "Type a command and AZARK will answer aloud..."
              }
              className="min-h-11 min-w-0 flex-1 bg-transparent font-sans text-xs text-foreground placeholder:text-ink-muted focus:outline-none"
            />
            <button
              type="submit"
              disabled={!quickPrompt.trim() || isThinking || isTranscribing}
              className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-35 motion-reduce:transition-none cursor-pointer"
              aria-label={isFa ? "ارسال" : "Send"}
            >
              <Send className="h-3.5 w-3.5" />
            </button>
          </form>
        )}

        <div className="inline-flex items-center gap-2 rounded-full border border-border-strong bg-surface/95 p-2 shadow-2xl">
          {/* Toggle compact keyboard input */}
          <button
            type="button"
            onClick={() => setShowQuickInput((v) => !v)}
            title={isFa ? "تایپ سریع دستور" : "Quick text input"}
            aria-expanded={showQuickInput}
            className={cn(
              "inline-flex h-11 w-11 items-center justify-center rounded-full border transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer",
              showQuickInput
                ? "border-primary/50 bg-primary/12 text-primary"
                : "border-transparent text-ink-secondary hover:bg-surface hover:text-foreground"
            )}
          >
            <Keyboard className="h-5 w-5" />
          </button>

          {/* Primary Speak / Stop / Interrupt Pill */}
          <button
            type="button"
            onClick={handleCoreClick}
            disabled={isTranscribing || isThinking || isWakingVoice}
            className={cn(
              "inline-flex h-11 items-center gap-2.5 rounded-full px-5 font-mono text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer disabled:opacity-45 sm:px-7",
              isRecording
                ? "bg-accent-danger text-primary-foreground hover:bg-accent-danger/90"
                : phase === "speaking"
                  ? "border border-primary/55 bg-primary/15 text-primary hover:bg-primary/25"
                  : "bg-primary text-primary-foreground hover:bg-primary/90"
            )}
          >
            {isWakingVoice ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>{voiceCopy.waking}</span>
              </>
            ) : isRecording ? (
              <>
                <Square className="h-3.5 w-3.5 fill-current" />
                <span>{isFa ? "ارسال صدا" : "Send"}</span>
              </>
            ) : phase === "speaking" ? (
              <>
                <Mic className="h-4 w-4" />
                <span>{isFa ? "قطع و صحبت" : "Interrupt"}</span>
              </>
            ) : (
              <>
                <Mic className="h-4 w-4" />
                <span>{isFa ? "صحبت (Space)" : "Speak (Space)"}</span>
              </>
            )}
          </button>

          {/* Secondary contextual button: Cancel recording, Stop speech, or Replay last reply */}
          {isRecording ? (
            <button
              type="button"
              onClick={cancelListening}
              title={isFa ? "لغو ضبط (Esc)" : "Cancel recording (Esc)"}
              className="inline-flex h-11 w-11 items-center justify-center rounded-full border border-transparent text-ink-secondary transition-colors hover:border-accent-danger/40 hover:bg-accent-danger/10 hover:text-accent-danger focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer"
            >
              <X className="h-5 w-5" />
            </button>
          ) : phase === "speaking" ? (
            <button
              type="button"
              onClick={() => voiceController.stop()}
              title={isFa ? "توقف پخش صدا" : "Stop speaking"}
              className="inline-flex h-11 w-11 items-center justify-center rounded-full border border-accent-danger/40 bg-accent-danger/10 text-accent-danger transition-colors hover:bg-accent-danger/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer"
            >
              <Square className="h-3.5 w-3.5 fill-current" />
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void handleReplayLast()}
              disabled={isTranscribing || isThinking}
              title={isFa ? "پخش مجدد آخرین پاسخ" : "Replay last response"}
              className="inline-flex h-11 w-11 items-center justify-center rounded-full border border-transparent text-ink-secondary transition-colors hover:bg-surface hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none disabled:opacity-40 cursor-pointer"
            >
              <RotateCcw className="h-5 w-5" />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
