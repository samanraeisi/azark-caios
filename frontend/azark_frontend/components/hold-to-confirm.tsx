"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";

export interface HoldToConfirmProps {
  onConfirm?: () => void;
  onCancel?: () => void;
  onProgress?: (progress: number) => void;
  duration?: number;
  tone?: "danger" | "neutral" | "accent";
  size?: "md" | "lg";
  label?: ReactNode;
  holdingLabel?: ReactNode;
  doneLabel?: ReactNode;
  resetAfter?: number;
  disabled?: boolean;
  theme?: "light" | "dark";
  icon?: ReactNode;
  className?: string;
}

type Phase = "idle" | "holding" | "done";

export function HoldToConfirm({
  onConfirm,
  onCancel,
  onProgress,
  duration = 1500,
  tone = "accent",
  size = "md",
  label = "Press and hold to confirm",
  holdingLabel = "Keep holding",
  doneLabel = "Confirmed",
  resetAfter = 0,
  disabled = false,
  theme,
  icon,
  className,
}: HoldToConfirmProps) {
  const instructionsId = useId();
  const [phase, setPhase] = useState<Phase>("idle");
  const buttonRef = useRef<HTMLButtonElement>(null);
  const animationRef = useRef<number | null>(null);
  const resetRef = useRef<number | null>(null);
  const startRef = useRef(0);
  const keyboardRef = useRef(false);

  const finish = useCallback(() => {
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    animationRef.current = null;
    setPhase("done");
    onProgress?.(1);
    onConfirm?.();
    if (resetAfter > 0) {
      resetRef.current = window.setTimeout(() => {
        buttonRef.current?.style.setProperty("--hold-progress", "0");
        setPhase("idle");
      }, resetAfter);
    }
  }, [onConfirm, onProgress, resetAfter]);

  const tick = useCallback(function animate(now: number) {
    const progress = Math.min(1, (now - startRef.current) / Math.max(1, duration));
    buttonRef.current?.style.setProperty("--hold-progress", String(progress));
    onProgress?.(progress);
    if (progress >= 1) {
      animationRef.current = null;
      finish();
      return;
    }
    animationRef.current = requestAnimationFrame(animate);
  }, [duration, finish, onProgress]);

  const start = () => {
    if (disabled || phase === "done") return;
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    startRef.current = performance.now();
    setPhase("holding");
    animationRef.current = requestAnimationFrame(tick);
  };

  const stop = () => {
    if (phase !== "holding") return;
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    animationRef.current = null;
    buttonRef.current?.style.setProperty("--hold-progress", "0");
    setPhase("idle");
    onProgress?.(0);
    onCancel?.();
  };

  useEffect(() => () => {
    if (animationRef.current !== null) cancelAnimationFrame(animationRef.current);
    if (resetRef.current !== null) window.clearTimeout(resetRef.current);
  }, []);

  const shown = phase === "done" ? doneLabel : phase === "holding" ? holdingLabel : label;

  return (
    <span className={`az-hold${className ? ` ${className}` : ""}`} data-tone={tone} data-size={size} data-phase={phase} data-theme={theme}>
      <style>{styles}</style>
      <button
        ref={buttonRef}
        className="az-hold-button"
        type="button"
        disabled={disabled}
        aria-describedby={instructionsId}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          start();
        }}
        onPointerUp={stop}
        onPointerCancel={stop}
        onLostPointerCapture={stop}
        onKeyDown={(event) => {
          if ((event.key === " " || event.key === "Enter") && !event.repeat) {
            event.preventDefault();
            keyboardRef.current = true;
            start();
          }
        }}
        onKeyUp={(event) => {
          if ((event.key === " " || event.key === "Enter") && keyboardRef.current) {
            keyboardRef.current = false;
            stop();
          }
        }}
        onBlur={() => {
          keyboardRef.current = false;
          stop();
        }}
        onContextMenu={(event) => event.preventDefault()}
      >
        <span className="az-hold-face">{icon}<span>{shown}</span></span>
        <span className="az-hold-progress" aria-hidden="true" />
      </button>
      <span id={instructionsId} className="az-hold-sr">Press and hold for {(duration / 1000).toFixed(1)} seconds.</span>
      <span className="az-hold-sr" role="status" aria-live="polite">
        {phase === "done" ? "Confirmation hold complete." : phase === "holding" ? "Hold to confirm." : ""}
      </span>
    </span>
  );
}

const styles = `
.az-hold,.az-hold *{box-sizing:border-box}
.az-hold{display:inline-flex;max-width:100%;--hold-tone:var(--accent-primary);--hold-on:var(--accent-primary-foreground)}
.az-hold[data-tone="danger"]{--hold-tone:var(--accent-danger);--hold-on:var(--primary-foreground)}
.az-hold[data-tone="neutral"]{--hold-tone:var(--border-strong);--hold-on:var(--text-primary)}
.az-hold-button{position:relative;display:inline-flex;min-width:176px;min-height:44px;align-items:center;justify-content:center;overflow:hidden;padding-inline:16px;border:1px solid color-mix(in srgb,var(--hold-tone) 55%,var(--border-subtle));border-radius:10px;color:var(--hold-tone);background:color-mix(in srgb,var(--hold-tone) 10%,var(--bg-surface));font-family:inherit;font-size:.78rem;font-weight:600;line-height:1.3;cursor:pointer;touch-action:none}
.az-hold[data-size="lg"] .az-hold-button{min-height:48px}
.az-hold-button:focus-visible{outline:2px solid var(--accent-primary);outline-offset:3px}
.az-hold-button:disabled{opacity:.5;cursor:not-allowed}
.az-hold-face{position:relative;z-index:1;display:inline-flex;align-items:center;justify-content:center;gap:8px}
.az-hold-progress{position:absolute;inset-block:0;inset-inline-start:0;width:calc(var(--hold-progress,0)*100%);background:var(--hold-tone);transition:width 80ms linear}
.az-hold[data-phase="holding"] .az-hold-face,.az-hold[data-phase="done"] .az-hold-face{color:var(--hold-on)}
.az-hold[data-phase="done"] .az-hold-progress{width:100%}
.az-hold[data-phase="holding"] .az-hold-button{border-color:var(--hold-tone)}
.az-hold-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media(prefers-reduced-motion:reduce){.az-hold *{transition:none!important;animation:none!important}}
`;
