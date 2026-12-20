"use client";

import { useCallback, useEffect, useState } from "react";
import { Eye, RefreshCw, ShieldCheck } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { bffFetch } from "@/lib/bff/clientFetch";
import { translateGatewayError, translateUiMessage } from "@/lib/ui/localeDictionary";
import { Button } from "@/components/ui/button";
import { ExpandableTable } from "@/components/expandable-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";

type PerceptionStatus = Record<string, unknown> & {
  kill_switch_engaged?: boolean;
  engaged?: boolean;
  provider_available?: boolean;
  guard_available?: boolean;
  chain_valid?: boolean;
  entry_count?: number;
};

type PerceptionAuditEntry = Record<string, unknown> & {
  id?: string | number;
  timestamp?: string;
  created_at?: string;
  kind?: string;
  action?: string;
  decision?: string;
  outcome?: string;
  actor?: string;
};

function readBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function StatusPill({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone: "emerald" | "amber" | "muted";
}) {
  const toneClass =
    tone === "emerald"
      ? "border-primary/40 bg-primary/10 text-primary"
      : tone === "amber"
        ? "border-accent-warning/40 bg-accent-warning/10 text-accent-warning"
        : "border-border-subtle bg-surface-elevated text-muted-foreground";
  return (
    <span className={`inline-flex min-h-8 items-center rounded-md border px-2.5 py-1 text-[11px] font-semibold ${toneClass}`}>
      <span className="text-muted-foreground">{label}: </span>
      <span className="ms-1">{value}</span>
    </span>
  );
}

export default function DesktopPerceptionCard() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [status, setStatus] = useState<PerceptionStatus | null>(null);
  const [audit, setAudit] = useState<PerceptionAuditEntry[]>([]);
  const [reason, setReason] = useState("");
  const [loading, setLoading] = useState(true);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const nextStatus = await bffFetch<PerceptionStatus>("/api/perception/status", { method: "GET" });
      setStatus(nextStatus);
    } catch (requestError) {
      setStatus(null);
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "Unavailable", isFa ? "fa" : "en"));
    } finally {
      setLoading(false);
    }
  }, [isFa]);

  const loadAudit = useCallback(async () => {
    setError(null);
    try {
      const response = await bffFetch<{ entries?: PerceptionAuditEntry[]; audit?: PerceptionAuditEntry[] }>(
        "/api/perception/audit?limit=50",
        { method: "GET" }
      );
      setAudit(Array.isArray(response.entries) ? response.entries : Array.isArray(response.audit) ? response.audit : []);
    } catch (requestError) {
      setAudit([]);
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "Unavailable", isFa ? "fa" : "en"));
    }
  }, [isFa]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadStatus();
      void loadAudit();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [loadAudit, loadStatus]);

  const refresh = () => {
    void loadStatus();
    void loadAudit();
  };

  const engage = status?.kill_switch_engaged === true || status?.engaged === true;
  const engaged = engage;
  const chainValid = readBoolean(status?.chain_valid);
  const providerAvailable = readBoolean(status?.provider_available);
  const guardAvailable = readBoolean(status?.guard_available);
  const entryCount =
    typeof status?.entry_count === "number" && Number.isFinite(status.entry_count) ? status.entry_count : null;

  const submitKillSwitch = async () => {
    if (!reason.trim() || mutating) return;
    setMutating(true);
    setError(null);
    setFeedback(null);
    try {
      const response = await bffFetch<Record<string, unknown>>("/api/perception/kill-switch", {
        method: "POST",
        headers: { "X-AZARK-Requested-With": "AzarkStudioBFF" },
        body: JSON.stringify({ engage: !engaged, reason: reason.trim(), confirmed: true }),
      });
      setFeedback(
        typeof response.message === "string"
          ? response.message
          : engaged
            ? isFa ? "خاموش‌کنی سامانه قابل مشاهده آزاد شد." : "Perception kill-switch released."
            : isFa ? "خاموش‌کنی سامانه فعال شد." : "Perception kill-switch engaged."
      );
      setReason("");
      await loadStatus();
    } catch (requestError) {
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "Perception action failed.", isFa ? "fa" : "en"));
    } finally {
      setMutating(false);
    }
  };

  const unavailable = isFa ? "دردسترس نیست" : "Unavailable";

  return (
    <section
      aria-labelledby="desktop-perception-heading"
      className="rounded-xl border border-border-subtle bg-surface p-3 text-foreground shadow-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
        <div className="flex min-w-0 items-center gap-2">
          <Eye className="size-4 shrink-0 text-primary" aria-hidden="true" />
          <h3 id="desktop-perception-heading" className="text-sm font-semibold">
            {isFa ? "کنترل ادراک دسکتاپ" : "Desktop Perception Control"}
          </h3>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={refresh} disabled={loading} className="min-h-9 gap-1.5">
          <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          {isFa ? "به‌روزرسانی" : "Refresh"}
        </Button>
      </div>

      <div className="mt-3 flex flex-wrap gap-2" aria-label={isFa ? "وضعیت ادراک" : "Perception status"}>
        <StatusPill
          label={isFa ? "Kill-Switch" : "Kill-Switch"}
          value={status ? engaged ? isFa ? "فعال" : "ENGAGED" : isFa ? "آزاد" : "RELEASED" : unavailable}
          tone={status ? engaged ? "amber" : "emerald" : "muted"}
        />
        <StatusPill
          label={isFa ? "تأمین‌کننده" : "Provider"}
          value={providerAvailable === null ? unavailable : providerAvailable ? isFa ? "آماده" : "AVAILABLE" : isFa ? "در دسترس نیست" : "UNAVAILABLE"}
          tone={providerAvailable ? "emerald" : providerAvailable === false ? "amber" : "muted"}
        />
        <StatusPill
          label={isFa ? "محافظ" : "Guard"}
          value={guardAvailable === null ? unavailable : guardAvailable ? isFa ? "آماده" : "AVAILABLE" : isFa ? "در دسترس نیست" : "UNAVAILABLE"}
          tone={guardAvailable ? "emerald" : guardAvailable === false ? "amber" : "muted"}
        />
        <StatusPill
          label={isFa ? "زنجیره ممیزی" : "Audit chain"}
          value={chainValid === null ? unavailable : chainValid ? isFa ? "سالم" : "VALID" : isFa ? "نامعتبر" : "INVALID"}
          tone={chainValid ? "emerald" : chainValid === false ? "amber" : "muted"}
        />
        {entryCount !== null && (
          <StatusPill
            label={isFa ? "ورودی‌ها" : "Entries"}
            value={String(entryCount)}
            tone="muted"
          />
        )}
      </div>

      {error && (
        <div role="alert" className="mt-3 rounded-md border border-accent-danger/40 bg-accent-danger/10 px-3 py-2 text-xs text-accent-danger">
          {error}
        </div>
      )}
      {feedback && (
        <div role="status" className="mt-3 flex items-center gap-2 rounded-md border border-primary/40 bg-primary/10 px-3 py-2 text-xs text-primary">
          <ShieldCheck className="size-4 shrink-0" aria-hidden="true" />
          {feedback}
        </div>
      )}

      <div className="mt-3 flex flex-col gap-2 rounded-lg border border-border-subtle bg-surface-elevated p-3 md:flex-row md:items-end">
        <label className="min-w-0 flex-1 text-xs font-medium text-muted-foreground">
          {isFa ? "دلیل عملیات" : "Operator reason"}
          <input
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={1000}
            placeholder={isFa ? "دلیل تشغيل یا آزادسازی را وارد کنید" : "Enter the engage or release reason"}
            className="mt-1 min-h-11 w-full rounded-md border border-border-strong bg-background px-3 text-sm text-foreground placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          />
        </label>
        <HoldToConfirm
          tone={engaged ? "neutral" : "danger"}
          size="lg"
          disabled={!reason.trim() || mutating}
          onConfirm={() => void submitKillSwitch()}
          label={engaged ? isFa ? "آزادسازی" : "Release" : isFa ? "فعال‌سازی" : "Engage"}
          holdingLabel={isFa ? "ادامه دهید" : "Keep holding"}
          doneLabel={isFa ? "تأیید شد" : "Confirmed"}
          resetAfter={1200}
        />
      </div>

      <div className="mt-3">
        <ExpandableTable<PerceptionAuditEntry>
          data={audit}
          caption={isFa ? "زنجیره ممیزی ادراک" : "Perception audit chain"}
          getRowId={(entry) => String(entry.id ?? entry.timestamp ?? entry.created_at ?? `${entry.kind ?? entry.action ?? "entry"}:${entry.actor ?? ""}`)}
          rowLabel={(entry) => `${entry.timestamp ?? entry.created_at ?? ""} ${entry.kind ?? entry.action ?? ""}`}
          columns={[
            {
              key: "timestamp",
              header: isFa ? "زمان" : "Timestamp",
              width: "24%",
              render: (entry) => <span className="font-mono text-xs">{entry.timestamp ?? entry.created_at ?? "—"}</span>,
            },
            {
              key: "kind",
              header: isFa ? "نوع / اقدام" : "Kind / Action",
              width: "24%",
              render: (entry) => <span>{String(entry.kind ?? entry.action ?? translateUiMessage("UNAVAILABLE", isFa ? "fa" : "en"))}</span>,
            },
            {
              key: "outcome",
              header: isFa ? "تصمیم / نتیجه" : "Decision / Outcome",
              render: (entry) => <span>{String(entry.decision ?? entry.outcome ?? translateUiMessage("UNAVAILABLE", isFa ? "fa" : "en"))}</span>,
            },
            {
              key: "actor",
              header: isFa ? "عامل" : "Actor",
              narrowHide: true,
              render: (entry) => <span dir="auto">{String(entry.actor ?? "—")}</span>,
            },
          ]}
          renderDetail={(entry) => (
            <dl className="grid gap-2 text-xs sm:grid-cols-2">
              {Object.entries(entry).map(([key, value]) => (
                <div key={key} className="min-w-0 rounded-md border border-border-subtle bg-surface px-2.5 py-2">
                  <dt className="font-mono text-[10px] uppercase text-muted-foreground">{key}</dt>
                  <dd className="mt-1 break-all whitespace-pre-wrap text-foreground">
                    {typeof value === "string" ? value : JSON.stringify(value)}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        />
      </div>
    </section>
  );
}
