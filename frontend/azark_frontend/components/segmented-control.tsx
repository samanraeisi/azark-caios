"use client";

import { useState } from "react";
import type { KeyboardEvent, ReactNode } from "react";

export interface SegmentOption {
  value: string;
  label: ReactNode;
  icon?: ReactNode;
  disabled?: boolean;
  id?: string;
  controls?: string;
}

export interface SegmentedControlProps {
  options: SegmentOption[];
  value?: string;
  defaultValue?: string;
  onChange?: (value: string) => void;
  size?: "sm" | "md" | "lg";
  fullWidth?: boolean;
  className?: string;
  selectionRole?: "radio" | "tab";
  "aria-label"?: string;
  "aria-labelledby"?: string;
}

export function SegmentedControl({
  options,
  value,
  defaultValue,
  onChange,
  size = "md",
  fullWidth = false,
  className,
  selectionRole = "radio",
  ...aria
}: SegmentedControlProps) {
  const [internalValue, setInternalValue] = useState(defaultValue ?? options[0]?.value ?? "");
  const current = value ?? internalValue;

  const select = (next: string) => {
    if (value === undefined) setInternalValue(next);
    onChange?.(next);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const enabled = options.filter((option) => !option.disabled);
    if (enabled.length === 0) return;
    const currentIndex = enabled.findIndex((option) => option.value === current);
    let nextIndex = -1;
    const rtl = getComputedStyle(event.currentTarget).direction === "rtl";
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (currentIndex + (event.key === "ArrowRight" && rtl ? -1 : 1) + enabled.length) % enabled.length;
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (currentIndex + (event.key === "ArrowLeft" && rtl ? 1 : -1) + enabled.length) % enabled.length;
    }
    if (event.key === "Home") nextIndex = 0;
    if (event.key === "End") nextIndex = enabled.length - 1;
    if (nextIndex < 0) return;
    event.preventDefault();
    const next = enabled[nextIndex];
    select(next.value);
    event.currentTarget.querySelector<HTMLButtonElement>(`[data-value="${CSS.escape(next.value)}"]`)?.focus();
  };

  const containerRole = selectionRole === "tab" ? "tablist" : "radiogroup";

  return (
    <div className={`az-segmented${fullWidth ? " is-full" : ""}${className ? ` ${className}` : ""}`} data-size={size}>
      <style>{styles}</style>
      <div className="az-segmented-track" role={containerRole} onKeyDown={handleKeyDown} {...aria}>
        {options.map((option) => {
          const selected = current === option.value;
          const role = selectionRole === "tab" ? "tab" : "radio";
          return (
            <button
              key={option.value}
              id={option.id}
              type="button"
              role={role}
              data-value={option.value}
              aria-checked={selectionRole === "radio" ? selected : undefined}
              aria-selected={selectionRole === "tab" ? selected : undefined}
              aria-controls={option.controls}
              aria-disabled={option.disabled || undefined}
              disabled={option.disabled}
              tabIndex={selected ? 0 : -1}
              className="az-segmented-option"
              onClick={() => select(option.value)}
            >
              {option.icon}
              <span>{option.label}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

const styles = `
.az-segmented,.az-segmented *{box-sizing:border-box}
.az-segmented{display:inline-flex;max-width:100%;color:var(--text-primary);font-size:.8rem}
.az-segmented.is-full{display:flex;width:100%}
.az-segmented-track{display:flex;max-width:100%;gap:3px;padding:3px;border:1px solid var(--border-subtle);border-radius:12px;background:var(--bg-surface-subtle);overflow-x:auto}
.az-segmented.is-full .az-segmented-track{width:100%}
.az-segmented-option{display:inline-flex;min-width:44px;min-height:44px;flex:0 0 auto;align-items:center;justify-content:center;gap:7px;padding-inline:12px;border:1px solid transparent;border-radius:9px;color:var(--text-secondary);background:transparent;font:inherit;white-space:nowrap;cursor:pointer}
.az-segmented.is-full .az-segmented-option{flex:1}
.az-segmented[data-size="sm"] .az-segmented-option{padding-inline:10px}
.az-segmented-option[aria-selected="true"],.az-segmented-option[aria-checked="true"]{border-color:var(--border-subtle);color:var(--text-primary);background:var(--bg-surface);box-shadow:0 1px 2px color-mix(in srgb,var(--text-primary) 12%,transparent)}
.az-segmented-option:hover:not(:disabled){color:var(--text-primary);background:var(--bg-surface-elevated)}
.az-segmented-option:focus-visible{outline:2px solid var(--accent-primary);outline-offset:2px}
.az-segmented-option:disabled{opacity:.55;cursor:not-allowed}
@media(prefers-reduced-motion:reduce){.az-segmented *{transition:none!important;animation:none!important}}
`;
