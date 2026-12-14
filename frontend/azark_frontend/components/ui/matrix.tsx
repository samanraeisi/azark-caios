"use client";

import React, { memo, useEffect, useMemo, useState } from "react";
import { cn } from "@/lib/ui/cn";

export type MatrixMode = "vu" | "loader" | "pulse" | "wave" | "idle";

export interface MatrixProps {
  rows?: number;
  cols?: number;
  mode?: MatrixMode;
  levels?: number[];
  size?: number;
  gap?: number;
  fps?: number;
  activeColor?: string;
  inactiveColor?: string;
  ariaLabel?: string;
  className?: string;
}

function buildFrame(
  rows: number,
  cols: number,
  mode: MatrixMode,
  step: number,
  levels?: number[]
): number[][] {
  const grid: number[][] = Array.from({ length: rows }, () =>
    Array.from({ length: cols }, () => 0.08)
  );

  if (mode === "vu" && levels && levels.length > 0) {
    // Symmetric center-weighted VU columns derived from live frequency bands
    for (let c = 0; c < cols; c++) {
      const idx = Math.min(levels.length - 1, Math.floor((c / cols) * levels.length));
      const lvl = Math.min(1, Math.max(0.05, levels[idx] ?? 0.08));
      const litHeight = lvl * rows;
      for (let r = 0; r < rows; r++) {
        const distFromBottom = rows - 1 - r;
        const delta = litHeight - distFromBottom;
        if (delta >= 1) {
          grid[r][c] = 0.92;
        } else if (delta > 0) {
          grid[r][c] = Math.max(0.25, delta);
        } else {
          grid[r][c] = 0.08;
        }
      }
    }
    return grid;
  }

  const cr = (rows - 1) / 2;
  const cc = (cols - 1) / 2;
  const maxDist = Math.hypot(cr, cc) || 1;

  if (mode === "loader") {
    // Minimalist rotating orbital sweep for synthesizing / thinking states
    const angle = (step * 0.42) % (Math.PI * 2);
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const dr = r - cr;
        const dc = c - cc;
        const dist = Math.hypot(dr, dc);
        if (dist < 0.65) {
          grid[r][c] = 0.45 + 0.25 * Math.sin(step * 0.35);
          continue;
        }
        const cellAngle = Math.atan2(dr, dc);
        let diff = cellAngle - angle;
        while (diff < -Math.PI) diff += Math.PI * 2;
        while (diff > Math.PI) diff -= Math.PI * 2;
        const ringFit = Math.max(0, 1 - Math.abs(dist - maxDist * 0.68) / 1.35);
        const arc = diff <= 0 && diff > -1.75 ? 1 + diff / 1.75 : 0;
        grid[r][c] = Math.min(1, 0.1 + ringFit * arc * 0.9);
      }
    }
    return grid;
  }

  if (mode === "pulse") {
    // Radial breathing ring for active listening / standby presence
    const waveRadius = ((step * 0.28) % (maxDist + 1.2));
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const dist = Math.hypot(r - cr, c - cc);
        const proximity = Math.max(0, 1 - Math.abs(dist - waveRadius) / 1.45);
        grid[r][c] = Math.min(1, 0.12 + proximity * 0.88);
      }
    }
    return grid;
  }

  if (mode === "wave") {
    // Smooth horizontal acoustic sine sweep
    for (let c = 0; c < cols; c++) {
      const targetRow = cr + Math.sin(c * 0.65 + step * 0.38) * (cr * 0.78);
      for (let r = 0; r < rows; r++) {
        const proximity = Math.max(0, 1 - Math.abs(r - targetRow) / 1.4);
        grid[r][c] = Math.min(1, 0.1 + proximity * 0.9);
      }
    }
    return grid;
  }

  // Calm geometric idle emblem
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const dist = Math.hypot(r - cr, c - cc);
      grid[r][c] = dist < 1.25 ? 0.55 : 0.14;
    }
  }
  return grid;
}

export const Matrix = memo(function Matrix({
  rows = 7,
  cols = 7,
  mode = "idle",
  levels,
  size = 4,
  gap = 2,
  fps = 14,
  activeColor = "#34D399",
  inactiveColor = "#27272A",
  ariaLabel = "AZARK acoustic matrix",
  className,
}: MatrixProps) {
  const [step, setStep] = useState(0);
  const needsTimer = mode === "loader" || mode === "pulse" || mode === "wave";

  useEffect(() => {
    if (!needsTimer) return;
    const intervalMs = Math.max(40, Math.round(1000 / fps));
    const timer = window.setInterval(() => {
      setStep((prev) => (prev + 1) % 3600);
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [needsTimer, fps]);

  const frame = useMemo(
    () => buildFrame(rows, cols, mode, step, levels),
    [rows, cols, mode, step, levels]
  );

  const width = cols * size + (cols - 1) * gap;
  const height = rows * size + (rows - 1) * gap;
  const radius = Math.max(1, size * 0.32);

  return (
    <svg
      role="img"
      aria-label={ariaLabel}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className={cn("shrink-0 select-none overflow-visible", className)}
    >
      {frame.map((row, rIdx) =>
        row.map((intensity, cIdx) => {
          const x = cIdx * (size + gap);
          const y = rIdx * (size + gap);
          const isLit = intensity > 0.18;
          return (
            <rect
              key={`${rIdx}-${cIdx}`}
              x={x}
              y={y}
              width={size}
              height={size}
              rx={radius}
              ry={radius}
              fill={isLit ? activeColor : inactiveColor}
              fillOpacity={isLit ? Number(intensity.toFixed(2)) : 0.48}
            />
          );
        })
      )}
    </svg>
  );
});

export default Matrix;
