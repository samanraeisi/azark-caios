"use client";

import React from "react";
import NumberFlow, { type Format } from "@number-flow/react";
import { motion, useReducedMotion } from "framer-motion";
import { cn } from "@/lib/ui/cn";

export interface MetricFlowNumberProps {
  /** Real numeric value; null/undefined renders placeholder without fabricating 0. */
  value: number | null | undefined;
  suffix?: string;
  prefix?: string;
  format?: Format;
  placeholder?: string;
  className?: string;
}

/**
 * Zero-WebGL animated numeric readout for live telemetry (CPU/RAM/GPU/Counts).
 * Respects prefers-reduced-motion and never fabricates 0 when telemetry is unavailable.
 */
export function MetricFlowNumber({
  value,
  suffix = "",
  prefix = "",
  format,
  placeholder = "--",
  className,
}: MetricFlowNumberProps) {
  const reduced = useReducedMotion();

  if (typeof value !== "number" || !Number.isFinite(value)) {
    return (
      <span dir="ltr" className={cn("tabular-nums", className)}>
        {placeholder}
      </span>
    );
  }

  if (reduced) {
    const formatted = format
      ? new Intl.NumberFormat("en-US", format).format(value)
      : String(value);
    return (
      <span dir="ltr" className={cn("tabular-nums", className)}>
        {prefix}
        {formatted}
        {suffix}
      </span>
    );
  }

  return (
    <span dir="ltr" className={cn("inline-flex items-baseline tabular-nums", className)}>
      <NumberFlow
        value={value}
        prefix={prefix}
        suffix={suffix}
        format={format}
        transformTiming={{ duration: 380, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }}
        spinTiming={{ duration: 380, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }}
      />
    </span>
  );
}

export interface TextShimmerProps {
  children: React.ReactNode;
  className?: string;
}

/**
 * Pure-CSS subtle shimmer for Reasoning / Transcribing / Synthesizing indicators.
 */
export function TextShimmer({ children, className }: TextShimmerProps) {
  return <span className={cn("azark-text-shimmer", className)}>{children}</span>;
}

export interface SurfaceEntranceProps {
  children: React.ReactNode;
  className?: string;
  delay?: number;
}

/**
 * Calm state-change entrance for panels and drawers (disabled when reduced-motion is set).
 */
export function SurfaceEntrance({ children, className, delay = 0 }: SurfaceEntranceProps) {
  const reduced = useReducedMotion();
  if (reduced) {
    return <div className={className}>{children}</div>;
  }
  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.22, delay, ease: [0.22, 1, 0.36, 1] }}
      className={className}
    >
      {children}
    </motion.div>
  );
}
