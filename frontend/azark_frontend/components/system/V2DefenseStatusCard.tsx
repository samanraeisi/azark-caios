"use client";

import { useEffect, useState, type ReactNode } from "react";
import { AlertTriangle, ShieldCheck } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { translateUiMessage } from "@/lib/ui/localeDictionary";
import { bffFetch } from "@/lib/bff/clientFetch";
import {
  defenseBadgeLabel,
  defenseBadgeTone,
  normalizeV2DefenseStatus,
  type NormalizedDefenseStatus,
  type DefensePillarStatus,
} from "@/lib/system/v2DefenseStatus";

function Ltr({ children }: { children: ReactNode }) {
  return (
    <bdi dir="ltr" className="font-mono">
      {children}
    </bdi>
  );
}

function localizedPillarLabel(pillar: DefensePillarStatus, isFa: boolean): ReactNode {
  if (!isFa) return pillar.label;
  switch (pillar.id) {
    case "mcp_hash_pinning":
      return <>پین‌گذاری <Ltr>MCP SHA-256</Ltr></>;
    case "privacy_gate":
      return <>دروازهٔ حریم خصوصی (<Ltr>D0–D3</Ltr>)</>;
    case "ifc_policy_gate":
      return <Ltr>IFC PolicyGate</Ltr>;
    case "flowsh_sandbox":
      return <>محیط ایزولهٔ پوستهٔ <Ltr>Flowsh</Ltr></>;
    case "living_memory":
      return "حافظهٔ زنده";
    case "skill_router":
      return <>مسیریاب <Ltr>Meta-Skill</Ltr></>;
    case "nightly_evolution":
      return "تکامل شبانه";
    default:
      return pillar.label;
  }
}

function localizedBadge(status: DefensePillarStatus["status"], isFa: boolean): string {
  return translateUiMessage(defenseBadgeLabel(status), isFa ? "fa" : "en");
}

function localizedDetail(pillar: DefensePillarStatus, isFa: boolean): ReactNode {
  if (!isFa) return pillar.detail;
  const translatedDetail = translateUiMessage(pillar.detail, "fa");
  if (translatedDetail !== pillar.detail) return translatedDetail;

  switch (pillar.id) {
    case "mcp_hash_pinning": {
      const match = pillar.detail.match(/^(.+) mode · (.+) pinned$/);
      return match ? (
        <>
          <Ltr>{match[1]}</Ltr> حالت · <Ltr>{match[2]}</Ltr> سرور پین‌شده
        </>
      ) : (
        <>وضعیت پین‌گذاری سرورهای <Ltr>MCP</Ltr> نامشخص است</>
      );
    }
    case "privacy_gate": {
      const match = pillar.detail.match(/^D3 (local-only|lock degraded) · (.+)$/);
      if (!match) return "وضعیت محدودیت خروجی شبکه نامشخص است";
      return (
        <>
          <Ltr>D3</Ltr>{" "}
          {match[1] === "local-only" ? "فقط محلی" : "قفل تضعیف‌شده"} ·{" "}
          <Ltr>{match[2]}</Ltr>
        </>
      );
    }
    case "ifc_policy_gate":
      return (
        <>
          موتور فعال: <Ltr>{pillar.detail}</Ltr>
        </>
      );
    case "flowsh_sandbox":
      return (
        <>
          <Ltr>bwrap</Ltr>{" "}
          {pillar.detail === "bwrap available" ? "در دسترس است" : "در دسترس نیست"}
        </>
      );
    case "living_memory": {
      const match = pillar.detail.match(
        /^Bi-Temporal (on|off) · A-MemGuard (on|off) · Retrieval ACL (on|off)$/
      );
      if (!match) return <>ذخیره‌سازی پایدار روی <Ltr>Neo4j</Ltr> / حافظهٔ موقت</>;
      return (
        <>
          پایدار روی <Ltr>Neo4j</Ltr> / حافظهٔ موقت · دوزمانی{" "}
          {match[1] === "on" ? "روشن" : "خاموش"} · <Ltr>A-MemGuard</Ltr>{" "}
          {match[2] === "on" ? "روشن" : "خاموش"} · مجوز بازیابی{" "}
          {match[3] === "on" ? "روشن" : "خاموش"}
        </>
      );
    }
    case "skill_router": {
      const match = pillar.detail.match(/^Cap (.+) active · Compiler (on|off)$/);
      if (!match) return "ظرفیت مسیریاب مهارت نامشخص است";
      return (
        <>
          سقف <Ltr>{match[1]}</Ltr> مهارت فعال · کامپایلر{" "}
          {match[2] === "on" ? "روشن" : "خاموش"}
        </>
      );
    }
    case "nightly_evolution": {
      const match = pillar.detail.match(/^(.+) · SleepGate (ready|not ready)$/);
      if (!match) return "وضعیت تکامل شبانه نامشخص است";
      const mode =
        match[1] === "dry_run"
          ? "اجرای آزمایشی"
          : match[1] === "enabled"
            ? "فعال"
            : match[1] === "disabled"
              ? "غیرفعال"
              : "نامشخص";
      return (
        <>
          {mode} · <Ltr>SleepGate</Ltr>{" "}
          {match[2] === "ready" ? "آماده" : "آماده نیست"}
        </>
      );
    }
    default:
      return "جزئیات وضعیت در دسترس نیست";
  }
}

export default function V2DefenseStatusCard() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [snapshot, setSnapshot] = useState<NormalizedDefenseStatus | null>(null);
  const statusCounts = snapshot?.pillars.reduce<Record<DefensePillarStatus["status"], number>>(
    (counts, pillar) => {
      counts[pillar.status] += 1;
      return counts;
    },
    { active: 0, "dry-run": 0, degraded: 0, unavailable: 0 }
  );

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
      dir={isFa ? "rtl" : "ltr"}
      className="rounded-xl border border-border-subtle bg-surface p-3 text-foreground shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-primary" aria-hidden="true" />
          <h2 id="v2-defense-status-title" className="text-sm font-semibold">
            {isFa ? (
              <>سیستم‌عامل زنده و ماتریس دفاعی <Ltr>v2.0</Ltr></>
            ) : (
              "v2.0 Living OS & Defense Matrix"
            )}
          </h2>
        </div>
        <div className="flex items-center gap-2 font-mono text-[10px] text-muted-foreground">
          {snapshot?.version ? (
            <bdi dir="ltr">{snapshot.version}</bdi>
          ) : isFa ? (
            "وضعیت ۲.۰"
          ) : (
            <bdi dir="ltr">2.0 status</bdi>
          )}
          {snapshot?.hasError && (
            <span className="inline-flex items-center gap-1 text-accent-warning">
              <AlertTriangle className="h-3 w-3" aria-hidden="true" />
              {isFa ? "تله‌متری ناقص" : "Partial telemetry"}
            </span>
          )}
        </div>
      </div>

      {!snapshot ? (
        <div role="status" className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }, (_, index) => (
            <div
              key={index}
              className="h-11 animate-pulse rounded-lg border border-border-subtle bg-surface-elevated"
            />
          ))}
          <span className="sr-only">
            {isFa ? "در حال بارگذاری وضعیت دفاعی…" : "Loading defense status…"}
          </span>
        </div>
      ) : (
        <>
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4" aria-label={isFa ? "خلاصه وضعیت دفاعی" : "Defense status summary"}>
            {(["active", "dry-run", "degraded", "unavailable"] as const).map((status) => (
              <div
                key={status}
                className="flex min-h-11 items-center justify-between gap-2 rounded-lg border border-border-subtle bg-canvas px-3 py-2"
              >
                <span
                  className={`rounded-full border px-2 py-0.5 font-mono text-[10px] ${defenseBadgeTone(status)}`}
                >
                  {localizedBadge(status, isFa)}
                </span>
                <span className="font-mono text-sm font-semibold tabular-nums text-foreground">
                  {statusCounts?.[status] ?? 0}
                </span>
              </div>
            ))}
          </div>
          <details className="mt-3 rounded-lg border border-border-subtle bg-surface">
            <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-3 px-3 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary">
              <span>{isFa ? "نمایش جزئیات هفت ستون دفاعی" : "View all seven defense pillars"}</span>
              <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                {snapshot.pillars.length}
              </span>
            </summary>
            <div className="grid gap-2 border-t border-border-subtle p-3 sm:grid-cols-2 xl:grid-cols-4">
              {snapshot.pillars.map((pillar) => (
                <article
                  key={pillar.id}
                  className="min-w-0 rounded-lg border border-border-subtle bg-canvas px-2.5 py-2"
                >
                  <div className="mb-1 flex items-start justify-between gap-2">
                    <h3 dir={isFa ? "rtl" : "ltr"} className="min-w-0 text-[11px] font-medium leading-4 text-ink-primary">
                      {localizedPillarLabel(pillar, isFa)}
                    </h3>
                    <span
                      className={`shrink-0 rounded-full border px-1.5 py-0.5 font-mono text-[9px] ${defenseBadgeTone(
                        pillar.status
                      )}`}
                    >
                      {localizedBadge(pillar.status, isFa)}
                    </span>
                  </div>
                  <p className="truncate font-mono text-[10px] text-ink-muted" title={isFa ? undefined : pillar.detail}>
                    {localizedDetail(pillar, isFa)}
                  </p>
                </article>
              ))}
            </div>
          </details>
        </>
      )}
    </section>
  );
}
