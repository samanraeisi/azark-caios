"use client";

import React, { useState, useEffect, useCallback } from "react";
import {
  BookOpen,
  Cpu,
  ExternalLink,
  Loader2,
  Database,
  ShieldCheck,
  AlertTriangle,
} from "lucide-react";
import { NomadVaultStatus, NomadSearchResultItem } from "@/types/nomad";
import { fetchNomadStatus, searchNomadVault } from "@/services/nomadApi";
import { EmptyPlaceholder, InlineAlert, SurfaceCard } from "@/components/ui/primitives";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { ExpandableTable } from "@/components/expandable-table";

interface NomadSearchRequest {
  query: string;
  requestId: number;
}

interface NomadVaultProps {
  searchRequest?: NomadSearchRequest | null;
}

function localizeSubsystemStatus(raw: string | undefined, isFa: boolean): string {
  const normalized = (raw || "").trim().toLowerCase();
  if (!isFa) {
    return normalized ? normalized.toUpperCase() : "UNAVAILABLE";
  }
  if (normalized === "online" || normalized === "ready" || normalized === "ok") return "آنلاین";
  if (normalized === "offline" || normalized === "down") return "آفلاین";
  if (normalized === "degraded") return "عملکرد محدود";
  return "ناموجود";
}

export default function NomadVault({ searchRequest }: NomadVaultProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [status, setStatus] = useState<NomadVaultStatus | null>(null);
  const [loadingStatus, setLoadingStatus] = useState<boolean>(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [searching, setSearching] = useState<boolean>(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [docResults, setDocResults] = useState<NomadSearchResultItem[]>([]);
  const [vectorResults, setVectorResults] = useState<NomadSearchResultItem[]>([]);
  const [hasSearched, setHasSearched] = useState<boolean>(false);

  const loadVaultStatus = useCallback(async () => {
    setLoadingStatus(true);
    try {
      const data = await fetchNomadStatus();
      setStatus(data);
      setStatusError(null);
    } catch (err: unknown) {
      setStatus(null);
      setStatusError(
        err instanceof Error
          ? err.message
          : isFa
            ? "ارتباط با سرویس خزانه آفلاین قطع است."
            : "Nomad offline vault service disconnected."
      );
    } finally {
      setLoadingStatus(false);
    }
  }, [isFa]);

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void loadVaultStatus();
    }, 0);
    return () => clearTimeout(initTimer);
  }, [loadVaultStatus]);

  const searchQuery = searchRequest?.query ?? "";
  const requestQuery = searchRequest?.query.trim() ?? "";
  const requestId = searchRequest?.requestId;

  useEffect(() => {
    if (!requestQuery) return;
    let active = true;
    const requestTimer = window.setTimeout(() => {
      setSearching(true);
      setHasSearched(true);
      setSearchError(null);
      void searchNomadVault(requestQuery, 5)
        .then((res) => {
          if (!active) return;
          setDocResults(Array.isArray(res.document_results) ? res.document_results : []);
          setVectorResults(Array.isArray(res.vector_results) ? res.vector_results : []);
        })
        .catch((err: unknown) => {
          if (!active) return;
          setDocResults([]);
          setVectorResults([]);
          setSearchError(
            err instanceof Error
              ? err.message
              : isFa
                ? "جستجو در خزانه آفلاین ناموفق بود."
                : "Offline vault query failed."
          );
        })
        .finally(() => {
          if (active) setSearching(false);
        });
    }, 0);
    return () => {
      active = false;
      window.clearTimeout(requestTimer);
    };
  }, [isFa, requestId, requestQuery]);

  const qdrantOnline = status?.qdrant?.status === "online";
  const kiwixOnline = status?.kiwix?.status === "online";
  const anySubsystemOnline = qdrantOnline || kiwixOnline;
  const totalPacks = (status?.kiwix?.books_count ?? 0) + (status?.qdrant?.points_count ?? 0);
  const totalMatches = docResults.length + vectorResults.length;

  return (
    <div className="space-y-5">
      {statusError && (
        <InlineAlert
          message={isFa ? `قطع ارتباط با سرور: ${statusError}` : `BACKEND DISCONNECTED: ${statusError}`}
          onRetry={loadVaultStatus}
        />
      )}

      {!loadingStatus && !statusError && status && !anySubsystemOnline && (
        <div className="flex items-center gap-2 border border-amber-accent/30 bg-amber-accent/10 p-3.5 text-xs font-sans text-amber-accent">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-accent" />
          <span>
            {isFa
              ? "زیرسیستم‌های آفلاین در دسترس نیستند: هر دو سرویس حافظه برداری و آرشیو اسناد هم‌اکنون خاموش‌اند."
              : "OFFLINE SUBSYSTEMS UNAVAILABLE: Both Nomad Qdrant and Kiwix offline server are currently offline."}
          </span>
        </div>
      )}

      {!loadingStatus && !statusError && status && anySubsystemOnline && totalPacks === 0 && (
        <div className="border border-border-strong bg-surface-subtle p-3.5 text-xs font-sans text-ink-secondary">
          {isFa
            ? "خزانه آماده است (۰ بسته نمایه‌شده): موتورهای آفلاین فعال‌اند اما هنوز هیچ بسته اسناد یا مجموعه برداری نمایه نشده است."
            : "VAULT READY (0 PACKS INDEXED): Offline engines are online, but no ZIM documentation packs or vector collections are indexed yet."}
        </div>
      )}

      <SurfaceCard padding="lg" className="azark-nomad-search-panel hud-panel rounded-md">
        <div className="azark-nomad-search-heading">
          <div className="flex items-center gap-2.5">
            <span className="azark-memory-search-mark">
              <BookOpen className="h-4 w-4" />
            </span>
            <div>
              <p>{isFa ? "آرشیو آفلاین" : "OFFLINE ARCHIVE"}</p>
              <h3>{isFa ? "جستجوی اسناد و دانش آفلاین" : "Document Search"}</h3>
            </div>
          </div>
          <span className="azark-nomad-search-mode">
            {isFa ? "اسناد آفلاین / برداری" : "KIWIX / VECTOR"}
          </span>
        </div>
        <p dir="auto" className="mt-3 break-words text-xs text-muted-foreground">
          {searchQuery
            ? isFa ? `آخرین پرسش: ${searchQuery}` : `Last query: ${searchQuery}`
            : isFa ? "برای جستجو از نوار فرمان دامنه استفاده کنید." : "Use the domain search command to query this vault."}
        </p>

        {searchError && (
          <InlineAlert
            message={isFa ? `خطا در جستجو: ${searchError}` : `SEARCH FAILED: ${searchError}`}
            className="mt-4"
          />
        )}

        {hasSearched && !searchError && (
          <div className="mt-6 space-y-4" aria-live="polite">
            <div className="azark-nomad-results-heading">
              {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
              {searching
                ? isFa
                  ? "در حال جستجو در آرشیو آفلاین"
                  : "SEARCHING OFFLINE ARCHIVE"
                : isFa
                  ? `نتایج آفلاین / ${totalMatches}`
                  : `OFFLINE MATCHES / ${totalMatches}`}
            </div>

            {totalMatches === 0 && !searching && (
              <EmptyPlaceholder
                icon={<BookOpen className="h-5 w-5" />}
                title={isFa ? "نتیجه‌ای یافت نشد" : "No offline matches"}
                description={
                  isFa
                    ? `هیچ سند یا برداری مطابق با «${searchQuery.trim()}» پیدا نشد.`
                    : `No documents or vectors matched “${searchQuery.trim()}”.`
                }
              />
            )}

            {totalMatches > 0 && (
              <ExpandableTable<NomadSearchResultItem>
                data={[...docResults, ...vectorResults]}
                caption={isFa ? "نتایج جستجوی خزانه آفلاین" : "Offline vault search results"}
                getRowId={(item) => `${item.type}:${item.id}`}
                rowLabel={(item) => `${item.title}, ${item.source}`}
                columns={[
                  { key: "title", header: isFa ? "عنوان" : "Title", render: (item) => <span className="font-medium text-foreground">{item.title}</span> },
                  { key: "source", header: isFa ? "منبع" : "Source", render: (item) => item.book || item.source },
                  { key: "type", header: isFa ? "نوع" : "Type", render: (item) => item.type === "document" ? (isFa ? "سند" : "Document") : (isFa ? "بردار" : "Vector"), narrowHide: true },
                  { key: "score", header: isFa ? "امتیاز" : "Score", render: (item) => typeof item.score === "number" ? <span className="tabular-nums">{item.score.toFixed(3)}</span> : "—", align: "right", narrowHide: true },
                ]}
                renderDetail={(item) => (
                  <div className="space-y-3">
                    {item.snippet && <p dir="auto" className="whitespace-pre-wrap text-start text-xs leading-relaxed text-foreground">{item.snippet}</p>}
                    <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted-foreground">
                      <span dir="ltr" className="font-mono">{item.id}</span>
                      {item.url && (
                        <a
                          href={item.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex min-h-11 items-center gap-2 text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                          aria-label={isFa ? `باز کردن ${item.title}` : `Open ${item.title}`}
                        >
                          <ExternalLink className="h-4 w-4" />
                          <span>{isFa ? "باز کردن سند آفلاین" : "Open offline document"}</span>
                        </a>
                      )}
                    </div>
                  </div>
                )}
              />
            )}
          </div>
        )}
      </SurfaceCard>

      {/* Vault Status Header */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <SurfaceCard padding="md" className="hud-panel flex items-center justify-between rounded-md">
          <div>
            <div className="font-sans text-xs text-ink-muted">
              {isFa ? "پایگاه برداری آفلاین" : "NOMAD QDRANT"}
            </div>
            <div className="mt-1 text-lg font-bold text-ink-primary tabular-nums">
              {loadingStatus ? "--" : (status?.qdrant?.points_count ?? "--")}{" "}
              <span className="text-xs font-normal text-ink-muted">
                {isFa ? "نقطه" : "Points"}
              </span>
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-ink-muted">
              {loadingStatus
                ? isFa
                  ? "در حال بررسی..."
                  : "Checking..."
                : localizeSubsystemStatus(status?.qdrant?.status, isFa)}
            </div>
          </div>
          <div
            className={`border p-2.5 ${
              qdrantOnline
                ? "border-emerald-accent/30 bg-emerald-accent/10 text-emerald-accent"
                : "border-border-strong bg-surface-elevated text-ink-muted"
            }`}
          >
            <Database className="h-5 w-5" />
          </div>
        </SurfaceCard>

        <SurfaceCard padding="md" className="hud-panel flex items-center justify-between rounded-md">
          <div>
            <div className="font-sans text-xs text-ink-muted">
              {isFa ? "بسته‌های اسناد آفلاین" : "KIWIX OFFLINE DOCS"}
            </div>
            <div className="mt-1 text-lg font-bold text-ink-primary tabular-nums">
              {loadingStatus ? "--" : (status?.kiwix?.books_count ?? "--")}{" "}
              <span className="text-xs font-normal text-ink-muted">
                {isFa ? "بسته فعال" : "Active Packs"}
              </span>
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-ink-muted">
              {loadingStatus
                ? isFa
                  ? "در حال بررسی..."
                  : "Checking..."
                : localizeSubsystemStatus(status?.kiwix?.status, isFa)}
            </div>
          </div>
          <div
            className={`border p-2.5 ${
              kiwixOnline
                ? "border-cyan-accent/30 bg-cyan-accent/10 text-cyan-accent"
                : "border-border-strong bg-surface-elevated text-ink-muted"
            }`}
          >
            <BookOpen className="h-5 w-5" />
          </div>
        </SurfaceCard>

        <SurfaceCard padding="md" className="hud-panel flex items-center justify-between rounded-md">
          <div className="min-w-0">
            <div className="font-sans text-xs text-ink-muted">
              {isFa ? "موتور بردارسازی" : "EMBEDDING ENGINE"}
            </div>
            <div dir="ltr" className="mt-1 max-w-[160px] truncate text-start font-mono text-sm font-bold text-ink-primary">
              {loadingStatus
                ? "--"
                : status?.embedding_engine?.model || (isFa ? "ناموجود" : "UNAVAILABLE")}
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-ink-muted">
              {loadingStatus
                ? isFa
                  ? "در حال بررسی..."
                  : "Checking..."
                : localizeSubsystemStatus(status?.embedding_engine?.status, isFa)}
            </div>
          </div>
          <div
            className={`border p-2.5 ${
              status?.embedding_engine?.status === "online"
                ? "border-cyan-accent/30 bg-cyan-accent/10 text-cyan-accent"
                : "border-border-strong bg-surface-elevated text-ink-muted"
            }`}
          >
            <Cpu className="h-5 w-5" />
          </div>
        </SurfaceCard>
      </div>
    </div>
  );
}
