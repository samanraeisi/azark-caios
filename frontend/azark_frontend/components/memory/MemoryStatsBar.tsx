"use client";

import React from "react";
import { Brain, Network, Database, Zap } from "lucide-react";
import { SubsystemStatus } from "@/types/memory";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

interface MemoryStatsBarProps {
  subsystems?: {
    semantic: SubsystemStatus;
    graph: SubsystemStatus;
    episodic: SubsystemStatus;
    shm_bridge: SubsystemStatus;
  };
}

export default function MemoryStatsBar({ subsystems }: MemoryStatsBarProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const bridgeStatus = subsystems?.shm_bridge.status;

  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-4">
      {/* Semantic Vector DB */}
      <div className="hud-panel flex items-center justify-between rounded-xl border border-border-subtle bg-surface p-3.5">
        <div className="min-w-0">
          <span className="font-mono text-[10px] uppercase text-ink-muted">
            {isFa ? "پایگاه برداری معنایی (Qdrant)" : "Semantic Vector DB"}
          </span>
          <div
            className={`mt-0.5 text-sm font-bold tabular-nums ${
              typeof subsystems?.semantic.vector_count === "number" ? "text-ink-primary" : "text-ink-muted"
            }`}
          >
            {typeof subsystems?.semantic.vector_count === "number"
              ? isFa
                ? `${subsystems.semantic.vector_count} بردار`
                : `${subsystems.semantic.vector_count} Vectors`
              : isFa
                ? "در دسترس نیست"
                : "Unavailable"}
          </div>
          <span dir="ltr" className="font-mono text-[10px] text-ink-muted">
            {subsystems?.semantic.mode || (isFa ? "وضعیت نامشخص" : "Mode not reported")}
          </span>
        </div>
        <div className="rounded-lg border border-cyan-accent/25 bg-cyan-accent/10 p-2 text-cyan-accent">
          <Brain className="h-4 w-4" />
        </div>
      </div>

      {/* Knowledge Graph */}
      <div className="hud-panel flex items-center justify-between rounded-xl border border-border-subtle bg-surface p-3.5">
        <div className="min-w-0">
          <span className="font-mono text-[10px] uppercase text-ink-muted">
            {isFa ? "گراف دانش (Neo4j)" : "Knowledge Graph"}
          </span>
          <div
            className={`mt-0.5 text-sm font-bold tabular-nums ${
              typeof subsystems?.graph.nodes_count === "number" ? "text-ink-primary" : "text-ink-muted"
            }`}
          >
            {typeof subsystems?.graph.nodes_count === "number"
              ? isFa
                ? `${subsystems.graph.nodes_count} موجودیت`
                : `${subsystems.graph.nodes_count} Entities`
              : isFa
                ? "در دسترس نیست"
                : "Unavailable"}
          </div>
          <span dir="ltr" className="font-mono text-[10px] text-ink-muted">
            {subsystems?.graph.mode || (isFa ? "وضعیت نامشخص" : "Mode not reported")}
          </span>
        </div>
        <div className="rounded-lg border border-cyan-accent/25 bg-cyan-accent/10 p-2 text-cyan-accent">
          <Network className="h-4 w-4" />
        </div>
      </div>

      {/* Episodic Timeline */}
      <div className="hud-panel flex items-center justify-between rounded-xl border border-border-subtle bg-surface p-3.5">
        <div className="min-w-0">
          <span className="font-mono text-[10px] uppercase text-ink-muted">
            {isFa ? "خط زمانی رویدادها (PostgreSQL)" : "Episodic Timeline"}
          </span>
          <div
            className={`mt-0.5 text-sm font-bold tabular-nums ${
              typeof subsystems?.episodic.records_count === "number" ? "text-ink-primary" : "text-ink-muted"
            }`}
          >
            {typeof subsystems?.episodic.records_count === "number"
              ? isFa
                ? `${subsystems.episodic.records_count} رویداد`
                : `${subsystems.episodic.records_count} Events`
              : isFa
                ? "در دسترس نیست"
                : "Unavailable"}
          </div>
          <span dir="ltr" className="font-mono text-[10px] text-ink-muted">
            {subsystems?.episodic.mode || (isFa ? "وضعیت نامشخص" : "Mode not reported")}
          </span>
        </div>
        <div className="rounded-lg border border-cyan-accent/25 bg-cyan-accent/10 p-2 text-cyan-accent">
          <Database className="h-4 w-4" />
        </div>
      </div>

      {/* Zero-Copy IPC Bridge */}
      <div className="hud-panel flex items-center justify-between rounded-xl border border-border-subtle bg-surface p-3.5">
        <div className="min-w-0">
          <span className="font-mono text-[10px] uppercase text-ink-muted">
            {isFa ? "پل حافظه مشترک (/dev/shm)" : "Zero-Copy IPC Bridge"}
          </span>
          <div
            className={`mt-0.5 text-sm font-bold ${
              bridgeStatus === "HEALTHY"
                ? "text-lime-accent"
                : bridgeStatus === "DEGRADED"
                  ? "text-amber-accent"
                  : "text-ink-muted"
            }`}
          >
            {bridgeStatus === "HEALTHY"
              ? isFa
                ? "سالم و فعال"
                : "HEALTHY"
              : bridgeStatus === "DEGRADED"
                ? isFa
                  ? "کاهش‌یافته"
                  : "DEGRADED"
                : isFa
                  ? "نامشخص"
                  : "Unavailable"}
          </div>
          <span
            className={`font-mono text-[10px] ${
              subsystems?.shm_bridge.zero_copy_ipc === true ? "text-lime-accent" : "text-ink-muted"
            }`}
          >
            {subsystems?.shm_bridge.zero_copy_ipc === true
              ? isFa
                ? "انتقال بدون کپی فعال است"
                : "Zero-copy enabled"
              : isFa
                ? "حالت شبیه‌سازی"
                : "Emulated mode"}
          </span>
        </div>
        <div className="rounded-lg border border-lime-accent/25 bg-lime-accent/10 p-2 text-lime-accent">
          <Zap className="h-4 w-4" />
        </div>
      </div>
    </div>
  );
}
