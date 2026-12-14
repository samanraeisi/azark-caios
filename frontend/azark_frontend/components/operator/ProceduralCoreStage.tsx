"use client";

import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { Maximize2, Orbit, ShieldCheck, Thermometer } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { StatusBadge } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
import {
  buildProceduralMesh,
  projectVertices,
  resolveOperatorVisualMode,
  type OperatorTelemetry,
  type ProceduralShapePreset,
} from "@/lib/operator/proceduralGeometry";

const STAGE_WIDTH = 480;
const STAGE_HEIGHT = 340;

const PRESET_LABELS: Record<ProceduralShapePreset, { en: string; fa: string }> = {
  icosahedron: { en: "Icosahedron", fa: "بیست‌وجهی" },
  torus_lattice: { en: "Torus Lattice", fa: "شبکه چنبره" },
  orbital_prism: { en: "Orbital Prism", fa: "منشور مداری" },
};

const FUSION_LABELS = {
  single: { en: "Single", fa: "تک‌مرحله‌ای" },
  cascade: { en: "Cascade", fa: "آبشاری" },
  critique: { en: "Serialized Critique", fa: "نقد سریالی" },
} as const;

const REVIEW_LABELS = {
  verified: { en: "Self-Review Verified", fa: "بازبینی تأییدشده" },
  pending: { en: "Self-Review Pending", fa: "بازبینی در انتظار" },
} as const;

const THERMAL_LABELS = {
  nominal: { en: "Thermal Nominal", fa: "حرارت عادی" },
  warm: { en: "Thermal Warm", fa: "حرارت گرم" },
  critical: { en: "Thermal Guard 82C", fa: "گارد حرارتی ۸۲ درجه" },
  unknown: { en: "Thermal Unknown", fa: "حرارت نامشخص" },
} as const;

export interface ProceduralCoreStageProps {
  telemetry?: OperatorTelemetry;
  preset?: ProceduralShapePreset;
  onPresetChange?: (preset: ProceduralShapePreset) => void;
  className?: string;
}

/**
 * Zero-VRAM parametric operator geometry rendered as a Canvas aura plus live SVG mesh.
 * The stage animates only when the user has not requested reduced motion.
 */
export default function ProceduralCoreStage({
  telemetry,
  preset,
  onPresetChange,
  className,
}: ProceduralCoreStageProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const mode = useMemo(() => resolveOperatorVisualMode(telemetry), [telemetry]);
  const [internalPreset, setInternalPreset] = useState<ProceduralShapePreset>(mode.shapePreset);
  const activePreset = preset ?? internalPreset;
  const [rotation, setRotation] = useState(0.7);
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReducedMotion(query.matches);
    update();
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    if (reducedMotion) return;
    let frame = 0;
    let last = performance.now();
    const tick = (now: number) => {
      const delta = (now - last) / 1000;
      last = now;
      setRotation((previous) => (previous + delta * 0.32) % (Math.PI * 2));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [reducedMotion]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) return;

    const { width, height } = canvas;
    context.clearRect(0, 0, width, height);

    const aura = context.createRadialGradient(
      width / 2,
      height / 2,
      12,
      width / 2,
      height / 2,
      Math.min(width, height) / 1.35
    );
    aura.addColorStop(0, `${mode.palette.glow}44`);
    aura.addColorStop(0.45, `${mode.palette.primary}18`);
    aura.addColorStop(1, "rgba(10,10,12,0)");
    context.fillStyle = aura;
    context.fillRect(0, 0, width, height);

    context.strokeStyle = `${mode.palette.primary}14`;
    context.lineWidth = 1;
    for (let x = 0; x <= width; x += 32) {
      context.beginPath();
      context.moveTo(x, 0);
      context.lineTo(x, height);
      context.stroke();
    }
    for (let y = 0; y <= height; y += 32) {
      context.beginPath();
      context.moveTo(0, y);
      context.lineTo(width, y);
      context.stroke();
    }
  }, [mode]);

  const mesh = useMemo(() => buildProceduralMesh(activePreset), [activePreset]);
  const projection = useMemo(
    () =>
      projectVertices(mesh, {
        width: STAGE_WIDTH,
        height: STAGE_HEIGHT,
        rotationX: 0.42 + Math.sin(rotation) * 0.12,
        rotationY: rotation,
        scale: 0.82,
        focalLength: 3.6,
        padding: 42,
      }),
    [mesh, rotation]
  );

  const handlePreset = (next: ProceduralShapePreset) => {
    if (preset === undefined) setInternalPreset(next);
    onPresetChange?.(next);
  };

  const thermalText =
    typeof telemetry?.thermal_celsius === "number"
      ? `${telemetry.thermal_celsius.toFixed(1)}°C`
      : typeof telemetry?.thermalCelsius === "number"
        ? `${telemetry.thermalCelsius.toFixed(1)}°C`
        : "—";

  return (
    <div
      dir={isFa ? "rtl" : "ltr"}
      className={cn(
        "relative overflow-hidden rounded-xl border border-white/[0.08] bg-[#0A0A0C]",
        className
      )}
    >
      <canvas
        ref={canvasRef}
        width={STAGE_WIDTH}
        height={STAGE_HEIGHT}
        className="pointer-events-none absolute inset-0 h-full w-full opacity-90"
      />

      <div className="relative flex flex-col gap-3 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Orbit className="h-4 w-4" style={{ color: mode.palette.primary }} />
            <div>
              <h3 className="text-xs font-semibold text-[#EDEDEF]">
                {isFa ? "صحنه هندسی اپراتور" : "Parametric Operator Core"}
              </h3>
              <p className="text-[10px] text-ink-muted">
                {isFa
                  ? "نمایش پارامتریک حالت زنده · بدون مصرف VRAM"
                  : "Reactive live-state geometry · zero VRAM"}
              </p>
            </div>
          </div>
          <StatusBadge tone={mode.reviewGate === "verified" ? "emerald" : "amber"} dot>
            {isFa ? REVIEW_LABELS[mode.reviewGate].fa : REVIEW_LABELS[mode.reviewGate].en}
          </StatusBadge>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <StatusBadge tone="cyan">
            {isFa ? FUSION_LABELS[mode.fusionTier].fa : FUSION_LABELS[mode.fusionTier].en}
          </StatusBadge>
          <StatusBadge tone={mode.modelTier === "teacher" ? "amber" : "emerald"}>
            {mode.modelTier === "teacher"
              ? isFa
                ? "۲۷B استاد"
                : "27B Teacher"
              : isFa
                ? "4B دانش‌آموز"
                : "4B Student"}
          </StatusBadge>
          <StatusBadge
            tone={
              mode.thermalState === "critical"
                ? "rose"
                : mode.thermalState === "warm"
                  ? "amber"
                  : mode.thermalState === "nominal"
                    ? "emerald"
                    : "neutral"
            }
          >
            <Thermometer className="h-3 w-3" />
            <span className="tabular-nums">{thermalText}</span>
          </StatusBadge>
          <span className="inline-flex items-center gap-1 text-[10px] text-ink-muted">
            <ShieldCheck className="h-3 w-3" style={{ color: mode.palette.accent }} />
            {isFa ? THERMAL_LABELS[mode.thermalState].fa : THERMAL_LABELS[mode.thermalState].en}
          </span>
        </div>

        <div className="relative">
          <svg
            viewBox={`0 0 ${STAGE_WIDTH} ${STAGE_HEIGHT}`}
            className="block h-auto w-full"
            role="img"
            aria-label={
              isFa
                ? "هندسه پارامتریک وضعیت اپراتور AZARK"
                : "AZARK operator state parametric geometry"
            }
          >
            <defs>
              <radialGradient id={`core-fill-${uid}`} cx="50%" cy="45%" r="55%">
                <stop offset="0%" stopColor={mode.palette.secondary} stopOpacity="0.5" />
                <stop offset="60%" stopColor={mode.palette.primary} stopOpacity="0.12" />
                <stop offset="100%" stopColor="#0A0A0C" stopOpacity="0" />
              </radialGradient>
              <filter id={`core-glow-${uid}`} x="-50%" y="-50%" width="200%" height="200%">
                <feGaussianBlur stdDeviation="4.5" result="blur" />
                <feMerge>
                  <feMergeNode in="blur" />
                  <feMergeNode in="SourceGraphic" />
                </feMerge>
              </filter>
            </defs>

            <circle
              cx={STAGE_WIDTH / 2}
              cy={STAGE_HEIGHT / 2}
              r={STAGE_HEIGHT / 2.1}
              fill={`url(#core-fill-${uid})`}
            />

            {Array.from({ length: mode.ringCount }).map((_, index) => (
              <circle
                key={`ring-${index}`}
                cx={STAGE_WIDTH / 2}
                cy={STAGE_HEIGHT / 2}
                r={70 + index * 26}
                fill="none"
                stroke={index === mode.ringCount - 1 ? mode.palette.accent : mode.palette.primary}
                strokeOpacity={0.24 - index * 0.04}
                strokeWidth={1}
                strokeDasharray={mode.reviewGate === "pending" ? "5 7" : undefined}
              />
            ))}

            <g>
              {projection.edges.map((edge, index) => {
                const from = projection.vertices[edge.a];
                const to = projection.vertices[edge.b];
                const depth = (from.depth + to.depth) / 2;
                const front = depth <= 0;
                return (
                  <line
                    key={`edge-${index}`}
                    x1={from.x}
                    y1={from.y}
                    x2={to.x}
                    y2={to.y}
                    stroke={front ? mode.palette.primary : mode.palette.secondary}
                    strokeOpacity={front ? 0.72 : 0.28}
                    strokeWidth={front ? 1.35 : 0.8}
                  />
                );
              })}
            </g>

            <g>
              {projection.vertices.map((vertex, index) => {
                const front = vertex.depth <= 0;
                const radius = (front ? 2.4 : 1.4) * vertex.perspective * mode.coreScale;
                return (
                  <circle
                    key={`vertex-${index}`}
                    cx={vertex.x}
                    cy={vertex.y}
                    r={Math.max(0.8, radius)}
                    fill={front ? mode.palette.accent : mode.palette.primary}
                    fillOpacity={front ? 0.92 : 0.5}
                  />
                );
              })}
            </g>

            <circle
              cx={STAGE_WIDTH / 2}
              cy={STAGE_HEIGHT / 2}
              r={16 * mode.coreScale}
              fill={mode.palette.primary}
              fillOpacity={0.16 + mode.energy * 0.2}
              stroke={mode.palette.accent}
              strokeOpacity={0.8}
              strokeWidth={1.4}
              filter={`url(#core-glow-${uid})`}
            />
          </svg>

          {mode.thermalState === "critical" && !reducedMotion && (
            <div className="pointer-events-none absolute inset-0 rounded-lg ring-1 ring-rose-accent/40 animate-pulse" />
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1">
            {(Object.keys(PRESET_LABELS) as ProceduralShapePreset[]).map((shape) => (
              <button
                key={shape}
                type="button"
                onClick={() => handlePreset(shape)}
                className={cn(
                  "inline-flex items-center gap-1 rounded-md border px-2 py-1 font-mono text-[10px] transition-colors cursor-pointer",
                  activePreset === shape
                    ? "border-white/30 bg-white/[0.08] text-[#EDEDEF]"
                    : "border-white/[0.08] bg-[#111115] text-ink-muted hover:text-ink-primary"
                )}
              >
                <Maximize2 className="h-3 w-3" />
                {isFa ? PRESET_LABELS[shape].fa : PRESET_LABELS[shape].en}
              </button>
            ))}
          </div>
          <span className="font-mono text-[10px] text-ink-muted tabular-nums">
            {isFa ? `انرژی ${(mode.energy * 100).toFixed(0)}٪` : `energy ${(mode.energy * 100).toFixed(0)}%`}
          </span>
        </div>
      </div>
    </div>
  );
}
