"use client";

import React, { useState, useEffect, useCallback } from "react";
import {
  BookOpen,
  Search,
  Cpu,
  ExternalLink,
  Loader2,
  Database,
  ShieldCheck,
  AlertTriangle,
} from "lucide-react";
import { NomadVaultStatus, NomadSearchResultItem } from "@/types/nomad";
import { fetchNomadStatus, searchNomadVault } from "@/services/nomadApi";
import { Button } from "@/components/ui/button";
import { EmptyPlaceholder, InlineAlert, SurfaceCard } from "@/components/ui/primitives";
import { Input } from "@/components/ui/input";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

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

export default function NomadVault() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [status, setStatus] = useState<NomadVaultStatus | null>(null);
  const [loadingStatus, setLoadingStatus] = useState<boolean>(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState<string>("");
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

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;

    setSearching(true);
    setHasSearched(true);
    setSearchError(null);
    try {
      const res = await searchNomadVault(searchQuery.trim(), 5);
      setDocResults(Array.isArray(res.document_results) ? res.document_results : []);
      setVectorResults(Array.isArray(res.vector_results) ? res.vector_results : []);
    } catch (err: unknown) {
      setDocResults([]);
      setVectorResults([]);
      setSearchError(
        err instanceof Error
          ? err.message
          : isFa
            ? "جستجو در خزانه آفلاین ناموفق بود."
            : "Offline vault query failed."
      );
    } finally {
      setSearching(false);
    }
  };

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
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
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

      {/* Offline Search */}
      <SurfaceCard padding="lg" className="azark-nomad-search-panel hud-panel rounded-md">
        <div className="azark-nomad-search-heading">
          <div className="flex items-center gap-2.5">
            <span className="azark-memory-search-mark">
              <Search className="h-4 w-4" />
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

        <form onSubmit={handleSearch} className="flex flex-col gap-2.5 sm:flex-row sm:gap-3">
          <div className="relative flex-1">
            <Search className="absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" />
            <Input
              type="search"
              aria-label={
                isFa
                  ? "جستجو در اسناد آفلاین و خزانه برداری"
                  : "Search offline documentation and vector vault"
              }
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={
                isFa
                  ? "جستجو در اسناد آفلاین یا حافظه برداری..."
                  : "Search offline docs or vectors..."
              }
              dir="auto"
              className="azark-nomad-search h-10 ps-10 text-sm"
            />
          </div>
          <Button
            type="submit"
            variant="outline"
            size="lg"
            disabled={searching || !searchQuery.trim()}
            className="azark-nomad-search-button azark-action-primary w-full sm:w-auto"
          >
            {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
            {searching
              ? isFa
                ? "در حال جستجو"
                : "Searching"
              : isFa
                ? "جستجوی آفلاین"
                : "Search offline"}
          </Button>
        </form>

        {searchError && (
          <InlineAlert
            message={isFa ? `خطا در جستجو: ${searchError}` : `SEARCH FAILED: ${searchError}`}
            className="mt-4"
          />
        )}

        {hasSearched && !searchError && (
          <div className="mt-6 space-y-4" aria-live="polite">
            <div className="azark-nomad-results-heading">
              <ShieldCheck className="h-4 w-4" />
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
                icon={<Search className="h-5 w-5" />}
                title={isFa ? "نتیجه‌ای یافت نشد" : "No offline matches"}
                description={
                  isFa
                    ? `هیچ سند یا برداری مطابق با «${searchQuery.trim()}» پیدا نشد.`
                    : `No documents or vectors matched “${searchQuery.trim()}”.`
                }
              />
            )}

            <div className="grid grid-cols-1 gap-3">
              {[...docResults, ...vectorResults].map((doc, idx) => (
                <SurfaceCard
                  key={`${doc.book ?? "archive"}-${doc.title}-${idx}`}
                  padding="md"
                  className="hud-panel rounded-md transition-colors hover:border-cyan-accent/30"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          dir="auto"
                          className="rounded border border-cyan-800/50 bg-cyan-950 px-2 py-0.5 font-mono text-[10px] text-cyan-300"
                        >
                          {doc.book || (isFa ? "آرشیو آفلاین" : "Kiwix / Vector")}
                        </span>
                        <h4 dir="auto" className="text-start text-sm font-semibold text-slate-200">
                          {doc.title}
                        </h4>
                      </div>
                      {doc.snippet && (
                        <p
                          dir="auto"
                          className="mt-2 text-start text-xs leading-relaxed text-slate-400"
                        >
                          {doc.snippet}
                        </p>
                      )}
                    </div>
                    {doc.url && (
                      <a
                        href={doc.url}
                        target="_blank"
                        rel="noreferrer"
                        className="shrink-0 p-2 text-slate-400 transition-colors hover:text-cyan-300"
                        title={isFa ? "باز کردن مقاله آفلاین" : "Open Offline Document"}
                        aria-label={isFa ? `باز کردن ${doc.title}` : `Open ${doc.title}`}
                      >
                        <ExternalLink className="h-4 w-4" />
                      </a>
                    )}
                  </div>
                </SurfaceCard>
              ))}
            </div>
          </div>
        )}
      </SurfaceCard>

      {/* Vault Status Header */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <SurfaceCard padding="md" className="hud-panel flex items-center justify-between rounded-md">
          <div>
            <div className="font-sans text-xs text-slate-400">
              {isFa ? "پایگاه برداری آفلاین" : "NOMAD QDRANT"}
            </div>
            <div className="mt-1 text-lg font-bold text-slate-200 tabular-nums">
              {loadingStatus ? "--" : (status?.qdrant?.points_count ?? "--")}{" "}
              <span className="text-xs font-normal text-slate-500">
                {isFa ? "نقطه" : "Points"}
              </span>
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-slate-500">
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
            <div className="font-sans text-xs text-slate-400">
              {isFa ? "بسته‌های اسناد آفلاین" : "KIWIX OFFLINE DOCS"}
            </div>
            <div className="mt-1 text-lg font-bold text-slate-200 tabular-nums">
              {loadingStatus ? "--" : (status?.kiwix?.books_count ?? "--")}{" "}
              <span className="text-xs font-normal text-slate-500">
                {isFa ? "بسته فعال" : "Active Packs"}
              </span>
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-slate-500">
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
            <div className="font-sans text-xs text-slate-400">
              {isFa ? "موتور بردارسازی" : "EMBEDDING ENGINE"}
            </div>
            <div dir="ltr" className="mt-1 max-w-[160px] truncate text-start font-mono text-sm font-bold text-slate-200">
              {loadingStatus
                ? "--"
                : status?.embedding_engine?.model || (isFa ? "ناموجود" : "UNAVAILABLE")}
            </div>
            <div className="mt-0.5 font-sans text-[10px] text-slate-500">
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
