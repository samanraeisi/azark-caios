"use client";

import type { ReactNode } from "react";

export type ProcessTimelineStatus = "complete" | "active" | "pending" | "failed" | "event";

export interface ProcessTimelineStage {
  id: string;
  label: string;
  status: ProcessTimelineStatus;
  statusLabel?: string;
  description?: ReactNode;
  timestamp?: string | null;
}

export interface ProcessTimelineProps {
  stages: ProcessTimelineStage[];
  ariaLabel: string;
  emptyMessage?: ReactNode;
  className?: string;
}

const STATUS_LABELS: Record<ProcessTimelineStatus, string> = {
  complete: "Completed",
  active: "In progress",
  pending: "Pending",
  failed: "Failed",
  event: "Event",
};

export function ProcessTimeline({
  stages,
  ariaLabel,
  emptyMessage = "No process stages available.",
  className,
}: ProcessTimelineProps) {
  return (
    <section
      className={`az-process-timeline${className ? ` ${className}` : ""}`}
      aria-label={ariaLabel}
    >
      <style>{styles}</style>
      {stages.length === 0 ? (
        <p className="az-process-timeline-empty">{emptyMessage}</p>
      ) : (
        <ol className="az-process-timeline-list">
          {stages.map((stage, index) => (
            <li
              key={stage.id}
              className="az-process-timeline-stage"
              data-status={stage.status}
              aria-current={stage.status === "active" ? "step" : undefined}
            >
              <span className="az-process-timeline-marker" aria-hidden="true">
                {String(index + 1).padStart(2, "0")}
              </span>
              <div className="az-process-timeline-content">
                <div className="az-process-timeline-heading">
                  <h3>{stage.label}</h3>
                  <span className="az-process-timeline-status">
                    {stage.statusLabel ?? STATUS_LABELS[stage.status]}
                  </span>
                </div>
                {stage.description != null && (
                  <p className="az-process-timeline-description">{stage.description}</p>
                )}
                {stage.timestamp && (
                  <time className="az-process-timeline-time">{stage.timestamp}</time>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

const styles = `
.az-process-timeline,.az-process-timeline *{box-sizing:border-box}
.az-process-timeline{min-width:0;color:var(--text-primary)}
.az-process-timeline-list{display:grid;gap:0;margin:0;padding:0;list-style:none}
.az-process-timeline-stage{position:relative;display:grid;grid-template-columns:2.5rem minmax(0,1fr);gap:.75rem;min-width:0;padding-block-end:1rem}
.az-process-timeline-stage:not(:last-child)::before{position:absolute;inset-block:2.35rem 0;inset-inline-start:1.15rem;width:1px;background:var(--border-subtle);content:""}
.az-process-timeline-marker{position:relative;z-index:1;display:grid;width:2.35rem;height:2.35rem;place-items:center;border:1px solid var(--border-strong);border-radius:9999px;background:var(--bg-surface);color:var(--text-secondary);font:600 .68rem/1 ui-monospace,monospace;font-variant-numeric:tabular-nums}
.az-process-timeline-stage[data-status="complete"] .az-process-timeline-marker{border-color:var(--accent-primary);background:var(--accent-primary);color:var(--accent-primary-foreground)}
.az-process-timeline-stage[data-status="active"] .az-process-timeline-marker{border:2px solid var(--accent-primary);color:var(--accent-primary)}
.az-process-timeline-stage[data-status="failed"] .az-process-timeline-marker{border-color:var(--accent-danger);color:var(--accent-danger)}
.az-process-timeline-content{min-width:0;padding-block:.15rem .65rem}
.az-process-timeline-heading{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.35rem .75rem}
.az-process-timeline-heading h3{min-width:0;margin:0;color:var(--text-primary);font-size:.875rem;font-weight:600;line-height:1.35}
.az-process-timeline-status{flex:none;color:var(--text-secondary);font-size:.7rem;line-height:1.4}
.az-process-timeline-stage[data-status="active"] .az-process-timeline-status{color:var(--accent-primary)}
.az-process-timeline-stage[data-status="failed"] .az-process-timeline-status{color:var(--accent-danger)}
.az-process-timeline-description{margin:.35rem 0 0;color:var(--text-secondary);font-size:.75rem;line-height:1.5;overflow-wrap:anywhere}
.az-process-timeline-time{display:block;margin-block-start:.35rem;color:var(--text-muted);font:500 .68rem/1.4 ui-monospace,monospace;font-variant-numeric:tabular-nums}
.az-process-timeline-empty{margin:0;color:var(--text-muted);font-size:.8rem;line-height:1.5}
@media(prefers-reduced-motion:reduce){.az-process-timeline *{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
`;
