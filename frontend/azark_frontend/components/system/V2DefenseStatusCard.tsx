"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ShieldCheck } from "lucide-react";
import { bffFetch } from "@/lib/bff/clientFetch";
import {
  defenseBadgeLabel,
  defenseBadgeTone,
  normalizeV2DefenseStatus,
  type NormalizedDefenseStatus,
} from "@/lib/system/v2DefenseStatus";

export default function V2DefenseStatusCard() {
  const [snapshot, setSnapshot] = useState<NormalizedDefenseStatus | null>(null);

  useEffect(() => {
    let active = true;
    bffFetch<unknown>("/api/system/v2-defense-status")
      .then((payload) => {
        if (active) setSnapshot(normalizeV2DefenseStatus(payload));
      })
      .catch(() => {
        if (active) setSnapshot(normalizeV2DefenseStatus({ error: "unavailable" }));
      });

    return () => {
      active = false;
    };
  }, []);

  return (
    <section
      aria-labelledby="v2-defense-status-title"
      aria-live="polite"
      className="rounded-xl border border-white/10 bg-[#101014] p-3 text-[#EDEDEF] shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-300" aria-hidden="true" />
          <h2 id="v2-defense-status-title" className="text-sm font-semibold">
            v2.0 Living OS &amp; Defense Matrix
          </h2>
        </div>
        <div className="flex items-center gap-2 font-mono text-[10px] text-ink-muted">
          <span>{snapshot?.version ?? "2.0 status"}</span>
          {snapshot?.hasError && (
            <span className="inline-flex items-center gap-1 text-amber-300">
              <AlertTriangle className="h-3 w-3" aria-hidden="true" />
              Partial telemetry
            </span>
          )}
        </div>
      </div>

      {!snapshot ? (
        <div role="status" className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 7 }, (_, index) => (
            <div
              key={index}
              className="h-14 animate-pulse rounded-lg border border-white/5 bg-white/[0.03]"
            />
          ))}
          <span className="sr-only">Loading defense status…</span>
        </div>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {snapshot.pillars.map((pillar) => (
            <article
              key={pillar.id}
              className="min-w-0 rounded-lg border border-white/[0.07] bg-black/20 px-2.5 py-2"
            >
              <div className="mb-1 flex items-start justify-between gap-2">
                <h3 className="min-w-0 text-[11px] font-medium leading-4 text-ink-primary">
                  {pillar.label}
                </h3>
                <span
                  className={`shrink-0 rounded-full border px-1.5 py-0.5 font-mono text-[9px] ${defenseBadgeTone(
                    pillar.status
                  )}`}
                >
                  {defenseBadgeLabel(pillar.status)}
                </span>
              </div>
              <p className="truncate font-mono text-[10px] text-ink-muted" title={pillar.detail}>
                {pillar.detail}
              </p>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
