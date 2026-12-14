"use client";

import React, { memo, useEffect, useRef } from "react";
import { cn } from "@/lib/ui/cn";

export interface LiveWaveformProps {
  active?: boolean;
  processing?: boolean;
  stream?: MediaStream | null;
  levels?: number[];
  mode?: "static" | "scrolling";
  height?: number;
  barWidth?: number;
  barGap?: number;
  barRadius?: number;
  barColor?: string;
  secondaryColor?: string;
  fadeEdges?: boolean;
  className?: string;
}

export const LiveWaveform = memo(function LiveWaveform({
  active = false,
  processing = false,
  stream = null,
  levels,
  mode = "static",
  height = 32,
  barWidth = 2.5,
  barGap = 2.5,
  barRadius = 1.5,
  barColor = "#34D399",
  secondaryColor = "#22D3EE",
  fadeEdges = true,
  className,
}: LiveWaveformProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const levelsRef = useRef<number[] | undefined>(levels);
  const historyRef = useRef<number[]>([]);

  useEffect(() => {
    levelsRef.current = levels;
  }, [levels]);

  // Keep canvas resolution locked to HiDPI container width via ResizeObserver
  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;

    const resize = () => {
      const rect = container.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.max(1, Math.floor(rect.width));
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${w}px`;
      canvas.style.height = `${height}px`;
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      }
    };

    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(container);
    return () => ro.disconnect();
  }, [height]);

  // Direct 60fps canvas rendering loop (zero React setState calls inside rAF)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    let rafId: number | null = null;
    let audioCtx: AudioContext | null = null;
    let analyser: AnalyserNode | null = null;
    let freqData: Uint8Array<ArrayBuffer> | null = null;

    if (active && stream) {
      try {
        const AudioCtx =
          window.AudioContext ||
          (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (AudioCtx) {
          audioCtx = new AudioCtx();
          const source = audioCtx.createMediaStreamSource(stream);
          analyser = audioCtx.createAnalyser();
          analyser.fftSize = 128;
          analyser.smoothingTimeConstant = 0.72;
          source.connect(analyser);
          freqData = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
        }
      } catch {
        analyser = null;
        freqData = null;
      }
    }

    let lastScrollPush = 0;

    const drawBar = (
      ctx: CanvasRenderingContext2D,
      x: number,
      y: number,
      w: number,
      h: number,
      r: number
    ) => {
      const rad = Math.min(r, w / 2, h / 2);
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, rad);
      ctx.fill();
    };

    const render = (now: number) => {
      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const width = canvas.width / dpr;
      const step = barWidth + barGap;
      const barCount = Math.max(4, Math.floor((width + barGap) / step));
      const totalDrawWidth = barCount * step - barGap;
      const startX = Math.max(0, (width - totalDrawWidth) / 2);
      const centerY = height / 2;

      ctx.clearRect(0, 0, width, height);

      const values = new Array<number>(barCount).fill(0.08);

      if (processing) {
        const t = now / 240;
        for (let i = 0; i < barCount; i++) {
          const norm = i / Math.max(1, barCount - 1);
          const env = Math.sin(norm * Math.PI);
          const wave = 0.22 + 0.34 * Math.abs(Math.sin(t - norm * 5.2));
          values[i] = Math.max(0.08, wave * (0.35 + 0.65 * env));
        }
      } else if (active && analyser && freqData) {
        analyser.getByteFrequencyData(freqData);
        if (mode === "scrolling") {
          // Compute instantaneous voice RMS energy and shift history left
          if (now - lastScrollPush >= 42) {
            lastScrollPush = now;
            let sum = 0;
            const span = Math.min(20, freqData.length - 1);
            for (let i = 1; i <= span; i++) {
              sum += (freqData[i] ?? 0) / 255;
            }
            const energy = Math.min(1, Math.max(0.08, Math.pow((sum / span) * 1.45, 0.78)));
            historyRef.current.push(energy);
            if (historyRef.current.length > barCount) {
              historyRef.current = historyRef.current.slice(-barCount);
            }
          }
          const offset = Math.max(0, barCount - historyRef.current.length);
          for (let i = 0; i < historyRef.current.length; i++) {
            values[offset + i] = historyRef.current[i] ?? 0.08;
          }
        } else {
          const half = Math.ceil(barCount / 2);
          const span = Math.min(22, freqData.length - 1);
          for (let i = 0; i < half; i++) {
            const idx = 1 + Math.floor((i / half) * span);
            const raw = (freqData[idx] ?? 0) / 255;
            const v = Math.min(1, Math.max(0.08, Math.pow(raw, 0.75)));
            values[half - 1 - i] = v;
            const mirrorIdx = half + i;
            if (mirrorIdx < barCount) values[mirrorIdx] = v;
          }
        }
      } else if (active && levelsRef.current && levelsRef.current.length > 0) {
        const src = levelsRef.current;
        for (let i = 0; i < barCount; i++) {
          const pos = (i / Math.max(1, barCount - 1)) * (src.length - 1);
          const lo = Math.floor(pos);
          const hi = Math.min(src.length - 1, lo + 1);
          const frac = pos - lo;
          const interp = (src[lo] ?? 0.08) * (1 - frac) + (src[hi] ?? 0.08) * frac;
          values[i] = Math.min(1, Math.max(0.08, interp));
        }
      }

      for (let i = 0; i < barCount; i++) {
        const val = values[i] ?? 0.08;
        const norm = barCount > 1 ? i / (barCount - 1) : 0.5;
        const distFromCenter = Math.abs(norm - 0.5) * 2;
        const edgeFade = fadeEdges ? Math.max(0.18, 1 - Math.pow(distFromCenter, 2.2) * 0.82) : 1;
        const barH = Math.max(3, val * (height - 4));
        const x = startX + i * step;
        const y = centerY - barH / 2;

        ctx.fillStyle = distFromCenter < 0.48 ? barColor : secondaryColor;
        ctx.globalAlpha = Number(Math.min(1, (0.3 + val * 0.7) * edgeFade).toFixed(3));
        drawBar(ctx, x, y, barWidth, barH, barRadius);
      }
      ctx.globalAlpha = 1;

      if (active || processing) {
        rafId = requestAnimationFrame(render);
      }
    };

    if (!active && !processing) {
      historyRef.current = [];
      render(performance.now());
      return;
    }

    rafId = requestAnimationFrame(render);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      if (audioCtx) {
        void audioCtx.close().catch(() => {});
      }
    };
  }, [active, processing, stream, mode, height, barWidth, barGap, barRadius, barColor, secondaryColor, fadeEdges]);

  return (
    <div
      ref={containerRef}
      dir="ltr"
      aria-hidden="true"
      className={cn("relative w-full overflow-hidden", className)}
      style={{ height }}
    >
      <canvas ref={canvasRef} className="block h-full w-full" />
    </div>
  );
});

export default LiveWaveform;
