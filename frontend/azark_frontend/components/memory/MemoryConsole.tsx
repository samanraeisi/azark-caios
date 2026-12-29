"use client";

import React, { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import {
  Brain,
  Database,
  Search,
  Loader2,
  ShieldCheck,
  RotateCcw,
  Layers,
  PlusCircle,
} from "lucide-react";
import {
  fetchMemoryOverview,
  injectMemoryNode,
  queryMemoryKnowledge,
  fetchMemoryPromotions,
  promoteMemoryRecord,
  rollbackMemoryRecord,
  resolveProgressiveContext,
} from "@/services/memoryApi";
import {
  MemoryOverviewResponse,
  MemoryItem,
  MemoryInjectPayload,
  MemoryPromotionRecord,
  ResolvedContextPackage,
} from "@/types/memory";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import MemoryStatsBar from "./MemoryStatsBar";
import MemoryInjector from "./MemoryInjector";
import { Button } from "@/components/ui/button";
import { EmptyPlaceholder, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import { Input } from "@/components/ui/input";
import { SearchCommand } from "@/components/search-command";
import { SegmentedControl } from "@/components/segmented-control";
import { ExpandableTable } from "@/components/expandable-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";

type MemoryValidityFilter = "ALL" | "RECENT" | "PROMOTED" | "SUPERSEDED";

function localizeMemoryType(type: string, isFa: boolean): string {
  if (!isFa) return type.replace(/_/g, " ");
  const map: Record<string, string> = {
    ALL: "همه",
    SEMANTIC_VECTOR: "بردار معنایی",
    KNOWLEDGE_GRAPH: "گراف دانش",
    EPISODIC_FACT: "رویداد زمانی",
  };
  return map[type] ?? type;
}

function localizeMemoryStore(store: string | undefined, isFa: boolean): string {
  const raw = (store || "").trim();
  if (!raw) return "";
  if (!isFa) return raw;
  const key = raw.toLowerCase();
  if (key.includes("qdrant")) return "پایگاه برداری";
  if (key.includes("neo4j")) return "گراف دانش";
  if (key.includes("postgres")) return "پایگاه رابطه‌ای";
  if (key.includes("kiwix")) return "آرشیو آفلاین";
  return raw;
}

function localizeSourceType(sourceType: string, isFa: boolean): string {
  if (!isFa) return sourceType;
  const map: Record<string, string> = {
    architecture_decision: "تصمیم معماری",
    operator_verified: "تأییدشده توسط اپراتور",
    manual_note: "یادداشت دستی",
  };
  return map[sourceType] ?? sourceType;
}

function localizeSensitivity(sensitivity: string, isFa: boolean): string {
  if (!isFa) return sensitivity;
  const map: Record<string, string> = {
    internal: "داخلی",
    personal: "شخصی",
    public_reference: "مرجع عمومی",
  };
  return map[sensitivity] ?? sensitivity;
}

function localizePromotionStatus(status: string, isFa: boolean): string {
  if (!isFa) return status;
  const key = status.toUpperCase();
  if (key === "ACTIVE") return "فعال";
  if (key === "ROLLED_BACK" || key === "REVOKED") return "بازگردانی‌شده";
  return status;
}

function localizeDepthTier(tier: string, isFa: boolean): string {
  if (!isFa) return tier;
  if (tier === "L0") return "سطح ۰";
  if (tier === "L1") return "سطح ۱";
  if (tier === "L2") return "سطح ۲";
  return tier;
}

function localizeRetrievalStatus(status: string, isFa: boolean): string {
  const key = status.trim().toLowerCase();
  if (!isFa) return status.toUpperCase();
  if (key === "grounded") return "مستند";
  if (key === "partial") return "مستندسازی جزئی";
  if (key === "failed") return "ناموفق";
  if (key === "empty" || key === "ungrounded") return "بدون سند";
  return status;
}

function formatMemoryTimestamp(raw: string | undefined): string {
  if (!raw) return "--";
  const parsed = Date.parse(raw);
  if (!Number.isFinite(parsed)) return raw;
  const iso = new Date(parsed).toISOString();
  return `${iso.slice(0, 10)} ${iso.slice(11, 16)}`;
}

function formatScorePercent(score: number | undefined): string {
  if (typeof score !== "number" || !Number.isFinite(score)) return "--";
  return `${Math.round(score * 100)}%`;
}

function getMemoryTypeTone(type: string): "cyan" | "amber" | "neutral" {
  if (type === "SEMANTIC_VECTOR") return "cyan";
  if (type === "EPISODIC_FACT") return "amber";
  return "neutral";
}

function localizeSourceTier(tier: string, isFa: boolean): string {
  if (!isFa) return tier;
  const key = tier.toLowerCase();
  if (key.includes("qdrant")) return "حافظه برداری";
  if (key.includes("code_ast") || key.includes("ast")) return "ساختار کد";
  if (key.includes("neo4j") || key.includes("graph")) return "گراف دانش";
  if (key.includes("kiwix")) return "آرشیو آفلاین";
  if (key.includes("vault")) return "خزانه یادداشت";
  return tier;
}

export default function MemoryConsole() {
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [subView, setSubView] = useState<"HYBRID" | "PROMOTIONS" | "RESOLVER">("HYBRID");
  const [data, setData] = useState<MemoryOverviewResponse | null>(null);
  const [isLoadingOverview, setIsLoadingOverview] = useState<boolean>(true);
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [isSearching, setIsSearching] = useState(false);
  const [hasSearched, setHasSearched] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [activeFilter, setActiveFilter] = useState<string>("ALL");
  const [validityFilter, setValidityFilter] = useState<MemoryValidityFilter>("ALL");
  const [recentCutoff, setRecentCutoff] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [promotionsError, setPromotionsError] = useState<string | null>(null);
  const searchActiveRef = useRef(false);

  const [promotions, setPromotions] = useState<MemoryPromotionRecord[]>([]);
  const [promoSubject, setPromoSubject] = useState("");
  const [promoContent, setPromoContent] = useState("");
  const [promoSourceType, setPromoSourceType] = useState("architecture_decision");
  const [promoSensitivity, setPromoSensitivity] = useState("internal");
  const [isPromoting, setIsPromoting] = useState(false);
  const [rollingBackId, setRollingBackId] = useState<string | null>(null);

  const [ctxQuery, setCtxQuery] = useState("");
  const [ctxDepth, setCtxDepth] = useState<"L0" | "L1" | "L2">("L1");
  const [ctxResult, setCtxResult] = useState<ResolvedContextPackage | null>(null);
  const [isResolvingCtx, setIsResolvingCtx] = useState(false);
  const [ctxError, setCtxError] = useState<string | null>(null);
  const [isSearchCommandOpen, setIsSearchCommandOpen] = useState(false);
  const loadData = useCallback(async () => {
    try {
      const res = await fetchMemoryOverview();
      setData(res);
      if (!searchActiveRef.current) {
        setMemories(Array.isArray(res.recent_memories) ? res.recent_memories : []);
      }
      setError(null);
      try {
        setPromotions(await fetchMemoryPromotions());
        setPromotionsError(null);
      } catch (promotionError) {
        setPromotions([]);
        setPromotionsError(
          promotionError instanceof Error
            ? promotionError.message
            : isFa
              ? "بارگذاری سوابق ارتقا ناموفق بود."
              : "Failed to load promotion history."
        );
      }
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : isFa
            ? "بارگذاری تله‌متری حافظه ناموفق بود."
            : "Failed to load Second Brain telemetry."
      );
    } finally {
      setIsLoadingOverview(false);
    }
  }, [isFa]);

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void loadData();
    }, 0);
    const unsubMem = subscribe("memory.*", () => void loadData());
    const unsubOp = subscribe("operator.task.state_changed", () => void loadData());
    const intv = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadData();
    }, streamStatus === "CONNECTED" ? 45000 : 12000);
    return () => {
      clearTimeout(initTimer);
      unsubMem();
      unsubOp();
      clearInterval(intv);
    };
  }, [loadData, streamStatus, subscribe]);

  const handleInject = async (payload: MemoryInjectPayload) => {
    const newItem = await injectMemoryNode(payload);
    setMemories((prev) => [newItem, ...prev]);
  };

  const handlePromoteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!promoSubject.trim() || !promoContent.trim() || isPromoting) return;
    setIsPromoting(true);
    try {
      const created = await promoteMemoryRecord({
        subject: promoSubject.trim(),
        content: promoContent.trim(),
        source_type: promoSourceType,
        source_ref: "memory_explorer_ui",
        sensitivity: promoSensitivity,
      });
      setPromotions((prev) => [created, ...prev]);
      setPromoSubject("");
      setPromoContent("");
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : isFa
            ? "ارتقای رکورد ناموفق بود."
            : "Promotion failed."
      );
    } finally {
      setIsPromoting(false);
    }
  };

  const handleRollback = async (promotionId: string) => {
    if (rollingBackId) return;
    setRollingBackId(promotionId);
    try {
      const updated = await rollbackMemoryRecord(promotionId);
      setPromotions((prev) =>
        prev.map((item) => (item.promotion_id === promotionId ? updated : item))
      );
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : isFa
            ? "بازگردانی رکورد ناموفق بود."
            : "Rollback failed."
      );
    } finally {
      setRollingBackId(null);
    }
  };

  const handleResolveContext = async (query: string) => {
    if (!query.trim() || isResolvingCtx) return;
    setCtxQuery(query.trim());
    setCtxError(null);
    setIsResolvingCtx(true);
    try {
      const pkg = await resolveProgressiveContext(query.trim(), ctxDepth);
      setCtxResult(pkg);
    } catch (err: unknown) {
      setCtxError(
        err instanceof Error
          ? err.message
          : isFa
            ? "استخراج زمینه ناموفق بود."
            : "Context resolution failed."
      );
    } finally {
      setIsResolvingCtx(false);
    }
  };

  const executeSearch = async (rawQuery: string) => {
    const query = rawQuery.trim();
    if (!query) {
      clearSearch();
      return;
    }

    searchActiveRef.current = true;
    setSearchQuery(query);
    setHasSearched(true);
    setIsSearching(true);
    setSearchError(null);
    try {
      const results = await queryMemoryKnowledge(
        query,
        activeFilter === "ALL" ? undefined : activeFilter
      );
      setMemories(Array.isArray(results) ? results : []);
    } catch (err: unknown) {
      setSearchError(
        err instanceof Error
          ? err.message
          : isFa
            ? "جستجو در حافظه ترکیبی ناموفق بود."
            : "Hybrid memory query failed."
      );
    } finally {
      setIsSearching(false);
    }
  };

  const handleDomainQuery = (query: string) => {
    if (subView === "RESOLVER") {
      void handleResolveContext(query);
      return;
    }
    setSubView("HYBRID");
    void executeSearch(query);
  };

  const clearSearch = () => {
    searchActiveRef.current = false;
    setSearchQuery("");
    setHasSearched(false);
    setSearchError(null);
    setMemories(Array.isArray(data?.recent_memories) ? data.recent_memories : []);
  };

  const promotedPointIds = useMemo(
    () =>
      new Set(
        promotions
          .filter((promotion) => promotion.status === "ACTIVE")
          .map((promotion) => promotion.qdrant_point_id)
      ),
    [promotions]
  );

  const filteredMemories = useMemo(() => {
    return memories.filter((memory) => {
      if (activeFilter !== "ALL" && memory.type !== activeFilter) return false;
      if (validityFilter === "RECENT") {
        const updatedAt = Date.parse(memory.updatedAt);
        return Number.isFinite(updatedAt) && updatedAt >= recentCutoff;
      }
      if (validityFilter === "PROMOTED") {
        return promotedPointIds.has(memory.id);
      }
      if (validityFilter === "SUPERSEDED") return false;
      return true;
    });
  }, [activeFilter, memories, promotedPointIds, recentCutoff, validityFilter]);

  const activePromotionsCount = useMemo(
    () => promotions.reduce((acc, p) => acc + (p.status === "ACTIVE" ? 1 : 0), 0),
    [promotions]
  );

  const subViewOptions = [
    { value: "HYBRID", label: isFa ? "حافظه سه‌گانه" : "Tri-Hybrid Memory", icon: <Brain className="h-3.5 w-3.5" /> },
    { value: "PROMOTIONS", label: isFa ? `ارتقا و بازگردانی (${activePromotionsCount})` : `Promotions & Rollback (${activePromotionsCount})`, icon: <ShieldCheck className="h-3.5 w-3.5" /> },
    { value: "RESOLVER", label: isFa ? "بازرس زمینه" : "Context Resolver", icon: <Layers className="h-3.5 w-3.5" /> },
  ];

  return (
    <div className="h-full space-y-4 overflow-y-auto p-4 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-subtle pb-3">
        <SegmentedControl
          options={subViewOptions}
          value={subView}
          onChange={(value) => setSubView(value as typeof subView)}
          selectionRole="radio"
          aria-label={isFa ? "نمای حافظه" : "Memory view"}
          className="max-w-full"
        />
        {subView !== "PROMOTIONS" && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setIsSearchCommandOpen(true)}
            className="min-h-11 shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Search className="h-3.5 w-3.5" />
            <span>
              {subView === "RESOLVER"
                ? isFa ? "استخراج زمینه" : "Resolve Context"
                : isFa ? "جستجو در حافظه" : "Search Memory"}
            </span>
          </Button>
        )}
      </div>

      {error && <InlineAlert message={error} onRetry={loadData} />}

      <SearchCommand
        open={isSearchCommandOpen}
        onOpenChange={setIsSearchCommandOpen}
        sections={[]}
        hotkey={false}
        locale={isFa ? "fa" : "en"}
        placeholder={
          subView === "RESOLVER"
            ? isFa ? "پرسش برای استخراج زمینه..." : "Query to resolve operational context..."
            : isFa ? "جستجو در حافظه ترکیبی..." : "Search hybrid memory..."
        }
        querySubmitLabel={
          subView === "RESOLVER"
            ? isFa ? "استخراج زمینه" : "Resolve context"
              : isFa ? "جستجو در حافظه" : "Search memory"
        }
        isQuerySubmitting={isSearching || isResolvingCtx}
        onQuerySubmit={handleDomainQuery}
      >
        {subView === "HYBRID" && (
          <SegmentedControl
            options={["ALL", "SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"].map((filter) => ({
              value: filter,
              label: localizeMemoryType(filter, isFa),
            }))}
            value={activeFilter}
            onChange={setActiveFilter}
            aria-label={isFa ? "فیلتر نوع حافظه" : "Memory type filter"}
            fullWidth
          />
        )}
        {subView === "RESOLVER" && (
          <label className="flex items-center justify-between gap-3 text-xs text-foreground">
            <span>{isFa ? "عمق استخراج" : "Resolution depth"}</span>
            <select
              value={ctxDepth}
              onChange={(event) => setCtxDepth(event.target.value as "L0" | "L1" | "L2")}
              className="min-h-11 rounded-md border border-border-strong bg-surface px-3 text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              {(["L0", "L1", "L2"] as const).map((tier) => (
                <option key={tier} value={tier}>{localizeDepthTier(tier, isFa)}</option>
              ))}
            </select>
          </label>
        )}
      </SearchCommand>

      {subView === "HYBRID" && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border-subtle bg-surface px-3 py-2">
          <span className="text-xs font-medium text-foreground" title={isFa ? "اخیر: به‌روزرسانی‌شده در ۳۰ روز گذشته" : "Recent means updated within the last 30 days"}>
            {isFa ? "فیلتر تازگی و اعتبار" : "Recency & validity"}
          </span>
          <SegmentedControl
            options={[
              { value: "ALL", label: isFa ? "همه" : "All" },
              { value: "RECENT", label: isFa ? "اخیر" : "Recent" },
              { value: "PROMOTED", label: isFa ? "ارتقایافته" : "Promoted" },
              { value: "SUPERSEDED", label: isFa ? "منسوخ‌شده" : "Superseded" },
            ]}
            value={validityFilter}
            onChange={(value) => {
              const nextFilter = value as MemoryValidityFilter;
              if (nextFilter === "RECENT") {
                setRecentCutoff(Date.now() - 30 * 24 * 60 * 60 * 1000);
              }
              setValidityFilter(nextFilter);
            }}
            aria-label={isFa ? "فیلتر تازگی و اعتبار حافظه" : "Memory recency and validity filter"}
            className="max-w-full"
          />
        </div>
      )}

      {subView === "HYBRID" && promotionsError && (
        <InlineAlert message={promotionsError} />
      )}

      {subView === "PROMOTIONS" && (
        <div className="space-y-4">
          {promotionsError && <InlineAlert message={promotionsError} />}
          <SurfaceCard padding="md" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-ink-primary">
                <PlusCircle className="h-4 w-4 text-primary" />
                {isFa
                  ? "ارتقای کنترل‌شده دانش به حافظه بلندمدت برداری"
                  : "Controlled Memory Promotion (Audited Qdrant Persistence)"}
              </h3>
              <StatusBadge tone="emerald">
                {isFa ? "ممیزی و بازگردانی" : "AUDIT + ROLLBACK"}
              </StatusBadge>
            </div>
            <form onSubmit={handlePromoteSubmit} className="space-y-3">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <Input
                  dir="auto"
                  value={promoSubject}
                  onChange={(e) => setPromoSubject(e.target.value)}
                  placeholder={
                    isFa
                      ? "عنوان تصمیم معماری یا یافته تأییدشده..."
                      : "Decision or verified finding title..."
                  }
                />
                <select
                  value={promoSourceType}
                  onChange={(e) => setPromoSourceType(e.target.value)}
                  className="rounded-md border border-input bg-surface px-2.5 py-2 font-sans text-xs text-ink-primary"
                >
                  <option value="architecture_decision">
                    {isFa ? "نوع منبع: تصمیم معماری" : "architecture_decision"}
                  </option>
                  <option value="operator_verified">
                    {isFa ? "نوع منبع: تأییدشده توسط اپراتور" : "operator_verified"}
                  </option>
                  <option value="manual_note">
                    {isFa ? "نوع منبع: یادداشت دستی" : "manual_note"}
                  </option>
                </select>
                <select
                  value={promoSensitivity}
                  onChange={(e) => setPromoSensitivity(e.target.value)}
                  className="rounded-md border border-input bg-surface px-2.5 py-2 font-sans text-xs text-ink-primary"
                >
                  <option value="internal">
                    {isFa ? "سطح حساسیت: داخلی" : "sensitivity: internal"}
                  </option>
                  <option value="personal">
                    {isFa ? "سطح حساسیت: شخصی" : "sensitivity: personal"}
                  </option>
                  <option value="public_reference">
                    {isFa ? "سطح حساسیت: مرجع عمومی" : "sensitivity: public_reference"}
                  </option>
                </select>
              </div>
              <textarea
                rows={3}
                dir="auto"
                value={promoContent}
                onChange={(e) => setPromoContent(e.target.value)}
                placeholder={
                  isFa
                    ? "متن دقیق دانش تأییدشده که باید با قابلیت بازگردانی در حافظه بلندمدت ثبت شود..."
                    : "Verified knowledge content to embed into Qdrant with audit trail..."
                }
                className="w-full rounded-md border border-input bg-canvas p-2.5 font-sans text-xs text-ink-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              />
              <div className="flex justify-end">
                <Button
                  type="submit"
                  variant="outline"
                  size="sm"
                  disabled={isPromoting || !promoSubject.trim() || !promoContent.trim()}
                  className="azark-action-primary"
                >
                  {isPromoting ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <ShieldCheck className="h-3.5 w-3.5" />
                  )}
                  <span>{isFa ? "ثبت و ارتقا به حافظه بلندمدت" : "Promote to Qdrant"}</span>
                </Button>
              </div>
            </form>
          </SurfaceCard>

          <div className="space-y-2.5">
            {promotions.length === 0 ? (
              <EmptyPlaceholder
                icon={<ShieldCheck className="h-5 w-5" />}
                title={isFa ? "هنوز رکوردی ارتقا داده نشده است" : "No audited promotions yet"}
                description={
                  isFa
                    ? "برای جلوگیری از آلودگی حافظه، فقط موارد تأییدشده از این بخش وارد حافظه بلندمدت می‌شوند."
                    : "Only explicitly promoted items enter long-term Qdrant memory."
                }
              />
            ) : (
              <ExpandableTable<MemoryPromotionRecord>
                data={promotions}
                caption={isFa ? "سوابق ارتقای حافظه" : "Memory promotion history"}
                getRowId={(item) => item.promotion_id}
                rowLabel={(item) => `${item.subject}, ${localizePromotionStatus(item.status, isFa)}`}
                columns={[
                    { key: "subject", header: isFa ? "موضوع" : "Subject", render: (item) => <span className="font-medium text-foreground">{item.subject}</span> },
                    { key: "status", header: isFa ? "وضعیت" : "Status", render: (item) => <StatusBadge tone={item.status === "ACTIVE" ? "emerald" : "neutral"}>{localizePromotionStatus(item.status, isFa)}</StatusBadge> },
                    { key: "source_type", header: isFa ? "منبع" : "Source", render: (item) => <StatusBadge tone="neutral">{localizeSourceType(item.source_type, isFa)}</StatusBadge>, narrowHide: true },
                    { key: "promoted_at", header: isFa ? "زمان ارتقا" : "Promoted", render: (item) => <span dir="ltr" className="font-mono text-xs text-muted-foreground tabular-nums">{formatMemoryTimestamp(item.promoted_at)}</span>, narrowHide: true },
                ]}
                renderDetail={(item) => (
                    <div className="space-y-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusBadge tone="neutral">{localizeSensitivity(item.sensitivity, isFa)}</StatusBadge>
                        <span dir="ltr" className="font-mono text-xs text-muted-foreground">{item.promotion_id}</span>
                      </div>
                      <p dir="auto" className="whitespace-pre-wrap rounded border border-border-subtle bg-surface p-3 text-start text-sm text-foreground">
                        {item.content}
                      </p>
                      <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-muted-foreground">
                        <span>{isFa ? "شناسه نقطه: " : "Point ID: "}<span dir="ltr" className="font-mono">{item.qdrant_point_id}</span></span>
                        <span>{isFa ? "مرجع منبع: " : "Source ref: "}<span dir="ltr" className="font-mono">{item.source_ref}</span></span>
                        <span>{isFa ? "ارتقا توسط: " : "Promoted by: "}<span dir="auto">{item.promoted_by}</span></span>
                        {item.rolled_back_at && <span>{isFa ? "زمان بازگردانی: " : "Rolled back: "}<span dir="ltr" className="font-mono">{item.rolled_back_at}</span></span>}
                        {item.rollback_reason && <span>{isFa ? "دلیل بازگردانی: " : "Rollback reason: "}{item.rollback_reason}</span>}
                      </div>
                      {item.status === "ACTIVE" && (
                        <div className="flex flex-wrap items-center gap-2">
                          <HoldToConfirm
                            tone="danger"
                            icon={<RotateCcw className="h-4 w-4" />}
                            label={isFa ? "برای بازگردانی نگه دارید" : "Hold to roll back"}
                            holdingLabel={isFa ? "برای تأیید نگه دارید..." : "Keep holding to confirm..."}
                            doneLabel={isFa ? "تأیید کامل شد" : "Confirmation complete"}
                            resetAfter={1200}
                            disabled={rollingBackId !== null}
                            onConfirm={() => void handleRollback(item.promotion_id)}
                          />
                          {rollingBackId === item.promotion_id && <Loader2 className="h-4 w-4 animate-spin text-primary" aria-label={isFa ? "در حال بازگردانی" : "Rolling back"} />}
                        </div>
                      )}
                    </div>
                )}
              />
            )}
          </div>
        </div>
      )}

      {subView === "RESOLVER" && (
        <div className="space-y-4">
          {ctxError && <InlineAlert message={ctxError} onRetry={() => void handleResolveContext(ctxQuery)} />}
          {isResolvingCtx && (
            <div className="flex items-center gap-2 rounded-md border border-border-subtle bg-surface p-3 text-sm text-muted-foreground" role="status" aria-live="polite">
              <Loader2 className="h-4 w-4 animate-spin text-primary" />
              <span>{isFa ? "در حال استخراج زمینه..." : "Resolving context..."}</span>
            </div>
          )}
          {ctxResult ? (
            <SurfaceCard padding="md" className="space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-foreground">
                    {isFa ? "زمینه بازیابی‌شده" : "Resolved context"}
                  </h3>
                  <p dir="auto" className="mt-1 break-words text-xs text-muted-foreground">{ctxQuery}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge tone={ctxResult.retrieval_status === "grounded" ? "emerald" : ctxResult.retrieval_status === "failed" ? "rose" : "amber"} dot>
                    {localizeRetrievalStatus(ctxResult.retrieval_status, isFa)}
                  </StatusBadge>
                  <StatusBadge tone="neutral">
                    {isFa ? `عمق: ${localizeDepthTier(ctxResult.depth, true)}` : `DEPTH: ${ctxResult.depth}`}
                  </StatusBadge>
                  <StatusBadge tone="neutral">
                    <span className="font-mono tabular-nums">
                      {Number.isFinite(ctxResult.estimated_tokens)
                        ? isFa
                          ? `${ctxResult.estimated_tokens} توکن`
                          : `${ctxResult.estimated_tokens} tokens`
                        : "--"}
                    </span>
                  </StatusBadge>
                </div>
              </div>
              {ctxResult.items.length ? (
                <ExpandableTable<(typeof ctxResult.items)[number] & { rowId: string }>
                  data={ctxResult.items.map((item, index) => ({ ...item, rowId: `${item.source_id}:${index}` }))}
                  caption={isFa ? "منابع و منشأ زمینه" : "Context sources and provenance"}
                  getRowId={(item) => item.rowId}
                  rowLabel={(item) => `${item.title}, ${localizeSourceTier(item.source_tier, isFa)}`}
                  columns={[
                    { key: "title", header: isFa ? "منبع" : "Source", render: (item) => <span className="font-medium text-foreground">{item.title || localizeSourceTier(item.source_tier, isFa)}</span> },
                    { key: "source_tier", header: isFa ? "لایه" : "Tier", render: (item) => (
                      <StatusBadge tone="emerald">
                        <Database className="h-3 w-3 shrink-0" aria-hidden="true" />
                        <span>{localizeSourceTier(item.source_tier, isFa)}</span>
                      </StatusBadge>
                    ) },
                    { key: "score", header: isFa ? "امتیاز" : "Score", render: (item) => <span className="font-mono text-xs tabular-nums">{formatScorePercent(item.score)}</span>, align: "right", narrowHide: true },
                  ]}
                  renderDetail={(item) => (
                    <div className="space-y-2 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusBadge tone="neutral">{localizeSensitivity(item.sensitivity, isFa)}</StatusBadge>
                        <span dir="ltr" className="font-mono text-muted-foreground">{item.source_id}</span>
                      </div>
                      <p dir="auto" className="whitespace-pre-wrap text-start leading-relaxed text-foreground">{item.excerpt}</p>
                    </div>
                  )}
                  single
                />
              ) : (
                <EmptyPlaceholder
                  icon={<Layers className="h-5 w-5" />}
                  title={isFa ? "منشأ بازیابی‌شده‌ای موجود نیست" : "No context sources returned"}
                  description={isFa ? "بسته زمینه وضعیت بازیابی را گزارش کرد اما موردی برای نمایش ندارد." : "The resolver returned no provenance records for this query."}
                />
              )}
            </SurfaceCard>
          ) : !isResolvingCtx ? (
            <EmptyPlaceholder
              icon={<Layers className="h-5 w-5" />}
              title={isFa ? "زمینه‌ای استخراج نشده است" : "No context resolved"}
              description={isFa ? "برای شروع، پرسش را از نوار جستجوی زمینه ارسال کنید." : "Submit a query from the context search command to inspect grounded sources."}
            />
          ) : null}
        </div>
      )}

      {subView === "HYBRID" && (
        <>
          <section className="azark-memory-header rounded-md border border-border-subtle bg-surface">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle px-4 py-3">
              <div className="flex min-w-0 items-center gap-2.5">
                <Brain className="h-4 w-4 shrink-0 text-cyan-accent" />
                <div>
                  <h2 className="text-sm font-semibold text-ink-primary">
                    {isFa ? "نمایه دانش ترکیبی" : "HYBRID KNOWLEDGE INDEX"}
                  </h2>
                </div>
              </div>
              <StatusBadge tone="neutral" className="azark-memory-search-count tabular-nums">
                {isSearching
                  ? isFa
                    ? "در حال جستجو"
                    : "SEARCHING"
                  : `${filteredMemories.length} ${
                      isFa
                        ? hasSearched
                          ? "نتیجه"
                          : "گره زنده"
                        : hasSearched
                          ? "MATCHES"
                          : "NODES"
                    }`}
              </StatusBadge>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
              <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs text-muted-foreground">
                {hasSearched && (
                  <StatusBadge tone="emerald" dot>
                    {isFa ? "جستجوی مستند" : "GROUNDED QUERY"}
                  </StatusBadge>
                )}
                <span dir="auto" className="break-words font-medium text-foreground">
                  {hasSearched
                    ? searchQuery
                    : isFa ? "نمایش حافظه‌های اخیر و زنده" : "Recent verified memory records"}
                </span>
              </div>
              {hasSearched && (
                <Button type="button" variant="ghost" size="sm" onClick={clearSearch} className="min-h-9 shrink-0">
                  {isFa ? "پاک‌سازی نتایج" : "Clear results"}
                </Button>
              )}
            </div>
          </section>

          {searchError && (
            <InlineAlert message={searchError} onRetry={() => void executeSearch(searchQuery)} className="azark-memory-error" />
          )}

          {isSearching ? (
            <div className="azark-memory-search-progress" role="status" aria-live="polite">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>
                {isFa ? "در حال جستجو در نمایه دانش..." : "Searching the knowledge index..."}
              </span>
            </div>
          ) : isLoadingOverview && !data ? (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2" role="status" aria-live="polite">
              {[1, 2, 3, 4].map((k) => (
                <div key={k} className="h-24 animate-pulse rounded-xl border border-border-subtle bg-surface" />
              ))}
            </div>
          ) : filteredMemories.length === 0 ? (
            <EmptyPlaceholder
              icon={<Brain className="h-5 w-5" />}
              title={
                validityFilter === "SUPERSEDED"
                  ? isFa
                    ? "فراداده منسوخ‌شدن موجود نیست"
                    : "No supersession metadata returned"
                  : hasSearched
                  ? isFa
                    ? "نتیجه‌ای یافت نشد"
                    : "No matching knowledge"
                  : data
                    ? isFa
                      ? "هنوز گره دانشی ثبت نشده است"
                      : "No knowledge nodes yet"
                    : isFa
                      ? "تله‌متری حافظه در دسترس نیست"
                      : "Memory telemetry unavailable"
              }
              description={
                validityFilter === "SUPERSEDED"
                  ? isFa
                    ? "پاسخ فعلی حافظه زمان یا مرجع منسوخ‌شدن را ارائه نمی‌کند؛ هیچ رکوردی بر اساس حدس نمایش داده نمی‌شود."
                    : "The current memory records expose no supersession or validity field, so this filter does not infer records."
                  : undefined
              }
              className="azark-memory-empty"
            />
          ) : (
            <ExpandableTable<MemoryItem>
              data={filteredMemories}
              caption={isFa ? "رکوردهای حافظه" : "Memory records"}
              getRowId={(item) => item.id}
              rowLabel={(item) => `${item.subject}, ${localizeMemoryType(item.type, isFa)}`}
              columns={[
                { key: "subject", header: isFa ? "موضوع" : "Subject", render: (item) => (
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="break-words font-medium text-foreground">{item.subject}</span>
                    {promotedPointIds.has(item.id) && (
                      <StatusBadge tone="emerald" dot className="shrink-0">
                        {isFa ? "ارتقایافته" : "PROMOTED"}
                      </StatusBadge>
                    )}
                  </div>
                ) },
                { key: "type", header: isFa ? "نوع" : "Type", render: (item) => (
                  <StatusBadge tone={getMemoryTypeTone(item.type)} className="whitespace-nowrap">
                    {localizeMemoryType(item.type, isFa)}
                  </StatusBadge>
                ) },
                { key: "store", header: isFa ? "مخزن / منشأ" : "Source", render: (item) => (
                  <StatusBadge tone="neutral" className="whitespace-nowrap">
                    <Database className="h-3 w-3 shrink-0 text-primary" aria-hidden="true" />
                    <span>{localizeMemoryStore(item.store, isFa) || "--"}</span>
                  </StatusBadge>
                ), narrowHide: true },
                { key: "similarity", header: isFa ? "شباهت" : "Similarity", render: (item) => (
                  <span className="font-mono text-xs font-semibold text-primary tabular-nums">
                    {formatScorePercent(item.similarity)}
                  </span>
                ), align: "right", narrowHide: true },
              ]}
              renderDetail={(item) => (
                <div className="space-y-3">
                  <p dir="auto" className="whitespace-pre-wrap rounded-md border border-border-subtle bg-surface p-3 text-start text-sm leading-relaxed text-foreground">
                    {item.content}
                  </p>
                  <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-muted-foreground">
                    <StatusBadge tone="neutral">
                      <span dir="ltr" className="break-all">{item.id}</span>
                    </StatusBadge>
                    <StatusBadge tone={getMemoryTypeTone(item.type)}>
                      {localizeMemoryType(item.type, isFa)}
                    </StatusBadge>
                    <StatusBadge tone="neutral">
                      <Database className="h-3 w-3 shrink-0 text-primary" aria-hidden="true" />
                      <span>{localizeMemoryStore(item.store, isFa) || "--"}</span>
                    </StatusBadge>
                    <StatusBadge tone="neutral">
                      <span dir="ltr" className="tabular-nums">{formatMemoryTimestamp(item.updatedAt)}</span>
                    </StatusBadge>
                    <StatusBadge
                      tone={
                        typeof item.similarity === "number" && Number.isFinite(item.similarity)
                          ? "emerald"
                          : "neutral"
                      }
                    >
                      <span className="tabular-nums">{formatScorePercent(item.similarity)}</span>
                    </StatusBadge>
                  </div>
                </div>
              )}
              single
            />
          )}

          <MemoryStatsBar subsystems={data?.subsystems} />
          <MemoryInjector onInject={handleInject} />
        </>
      )}
    </div>
  );
}
