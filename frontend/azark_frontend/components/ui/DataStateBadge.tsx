"use client";

import React from "react";
import { DataState } from "@/types/overview";

interface DataStateBadgeProps {
  state?: DataState | string | null;
  labelPrefix?: string;
  locale?: "fa" | "en";
  className?: string;
}

const STATE_STYLES: Record<DataState, { text: string; dot: string; label: string }> = {
  real: {
    text: "border-[#34D399]/30 bg-[#34D399]/10 text-[#34D399]",
    dot: "bg-[#34D399]",
    label: "REAL",
  },
  degraded: {
    text: "border-amber-400/30 bg-amber-400/10 text-amber-300",
    dot: "bg-amber-400",
    label: "DEGRADED",
  },
  unavailable: {
    text: "border-rose-400/30 bg-rose-400/10 text-rose-300",
    dot: "bg-rose-400",
    label: "UNAVAILABLE",
  },
  simulated: {
    text: "border-sky-400/30 bg-sky-400/10 text-sky-300",
    dot: "bg-sky-400",
    label: "SIMULATED",
  },
};

/**
 * Displays truthful subsystem data integrity classification (real, degraded, unavailable, simulated).
 */
export function DataStateBadge({
  state,
  labelPrefix,
  locale = "en",
  className = "",
}: DataStateBadgeProps) {
  const normalized = (typeof state === "string" ? state.toLowerCase() : "unavailable") as DataState;
  const spec = STATE_STYLES[normalized] ?? STATE_STYLES.unavailable;
  const stateLabel =
    locale === "fa"
      ? {
          real: "واقعی",
          degraded: "کاهش‌یافته",
          unavailable: "در دسترس نیست",
          simulated: "شبیه‌سازی‌شده",
        }[normalized as DataState] ?? "در دسترس نیست"
      : spec.label;
  const prefix = labelPrefix ? `${labelPrefix} ` : "";

  return (
    <span
      className={`inline-flex items-center gap-1.5 border px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider tabular-nums transition-colors duration-150 ${spec.text} ${className}`}
      aria-label={locale === "fa" ? `${prefix}وضعیت داده: ${stateLabel}` : `${prefix}data state: ${stateLabel}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${spec.dot}`} aria-hidden="true" />
      {labelPrefix ? `${labelPrefix}: ` : ""}
      {stateLabel}
    </span>
  );
}
