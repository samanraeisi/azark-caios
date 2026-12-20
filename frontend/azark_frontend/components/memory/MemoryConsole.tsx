"use client";

import React, { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import {
  Brain,
  Search,
  HardDrive,
  Loader2,
  X,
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
import NomadVault from "./NomadVault";
import { Button } from "@/components/ui/button";
import { EmptyPlaceholder, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import { Input } from "@/components/ui/input";

const DEFAULT_CTX_QUERY_FA = "معماری حافظه و گیت سیاست در سیستم‌عامل آذارک چطور کار می‌کند؟";
const DEFAULT_CTX_QUERY_EN = "How do Tri-Hybrid Memory and PolicyGate work in AZARK OS?";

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
  if (key === "empty" || key === "ungrounded") return "بدون سند";
  return status;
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

  const [subView, setSubView] = useState<"HYBRID" | "PROMOTIONS" | "RESOLVER" | "NOMAD">("HYBRID");
  const [data, setData] = useState<MemoryOverviewResponse | null>(null);
  const [isLoadingOverview, setIsLoadingOverview] = useState<boolean>(true);
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [isSearching, setIsSearching] = useState(false);
  const [hasSearched, setHasSearched] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [activeFilter, setActiveFilter] = useState<string>("ALL");
  const [error, setError] = useState<string | null>(null);
  const searchActiveRef = useRef(false);

  const [promotions, setPromotions] = useState<MemoryPromotionRecord[]>([]);
  const [promoSubject, setPromoSubject] = useState("");
  const [promoContent, setPromoContent] = useState("");
  const [promoSourceType, setPromoSourceType] = useState("architecture_decision");
  const [promoSensitivity, setPromoSensitivity] = useState("internal");
  const [isPromoting, setIsPromoting] = useState(false);
  const [rollingBackId, setRollingBackId] = useState<string | null>(null);

  const [ctxQuery, setCtxQuery] = useState<string>(() =>
    locale === "fa" ? DEFAULT_CTX_QUERY_FA : DEFAULT_CTX_QUERY_EN
  );
  const [ctxDepth, setCtxDepth] = useState<"L0" | "L1" | "L2">("L1");
  const [ctxResult, setCtxResult] = useState<ResolvedContextPackage | null>(null);
  const [isResolvingCtx, setIsResolvingCtx] = useState(false);

  const [prevIsFa, setPrevIsFa] = useState(isFa);
  if (isFa !== prevIsFa) {
    setPrevIsFa(isFa);
    setCtxQuery((prev) => {
      if (prev === DEFAULT_CTX_QUERY_FA && !isFa) return DEFAULT_CTX_QUERY_EN;
      if (prev === DEFAULT_CTX_QUERY_EN && isFa) return DEFAULT_CTX_QUERY_FA;
      return prev;
    });
  }

  const loadData = useCallback(async () => {
    try {
      const [res, promoList] = await Promise.all([
        fetchMemoryOverview(),
        fetchMemoryPromotions().catch(() => []),
      ]);
      setData(res);
      setPromotions(promoList);
      if (!searchActiveRef.current) {
        setMemories(Array.isArray(res.recent_memories) ? res.recent_memories : []);
      }
      setError(null);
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

  const handleResolveContext = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!ctxQuery.trim() || isResolvingCtx) return;
    setIsResolvingCtx(true);
    try {
      const pkg = await resolveProgressiveContext(ctxQuery.trim(), ctxDepth);
      setCtxResult(pkg);
    } catch (err: unknown) {
      setError(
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

  const executeSearch = async () => {
    const query = searchQuery.trim();
    if (!query) {
      clearSearch();
      return;
    }

    searchActiveRef.current = true;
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

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();
    void executeSearch();
  };

  const clearSearch = () => {
    searchActiveRef.current = false;
    setSearchQuery("");
    setHasSearched(false);
    setSearchError(null);
    setMemories(Array.isArray(data?.recent_memories) ? data.recent_memories : []);
  };

  const filteredMemories = useMemo(
    () => memories.filter((m) => activeFilter === "ALL" || m.type === activeFilter),
    [memories, activeFilter]
  );

  const activePromotionsCount = useMemo(
    () => promotions.reduce((acc, p) => acc + (p.status === "ACTIVE" ? 1 : 0), 0),
    [promotions]
  );

  return (
    <div className="h-full space-y-4 overflow-y-auto p-4 md:p-6">
      {/* Sub-navigation Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setSubView("HYBRID")}
            className={subView === "HYBRID" ? "border-cyan-accent/50 bg-cyan-accent/15 text-cyan-accent" : ""}
          >
            <Brain className="h-3.5 w-3.5" />
            <span>{isFa ? "حافظه سه‌گانه" : "Tri-Hybrid Memory"}</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setSubView("PROMOTIONS")}
            className={subView === "PROMOTIONS" ? "border-emerald-400/50 bg-emerald-500/15 text-emerald-300" : ""}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>
              {isFa
                ? `ارتقا و بازگردانی (${activePromotionsCount})`
                : `Promotions & Rollback (${activePromotionsCount})`}
            </span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setSubView("RESOLVER")}
            className={subView === "RESOLVER" ? "border-violet-400/50 bg-violet-500/15 text-violet-300" : ""}
          >
            <Layers className="h-3.5 w-3.5" />
            <span>{isFa ? "بازرس زمینه لایه‌ای" : "Context Resolver L0/L1/L2"}</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setSubView("NOMAD")}
            className={subView === "NOMAD" ? "border-amber-400/50 bg-amber-500/15 text-amber-300" : ""}
          >
            <HardDrive className="h-3.5 w-3.5" />
            <span>{isFa ? "خزانه اسناد آفلاین" : "Nomad & Kiwix Vault"}</span>
          </Button>
        </div>
      </div>

      {error && <InlineAlert message={error} onRetry={loadData} />}

      {subView === "NOMAD" && <NomadVault />}

      {subView === "PROMOTIONS" && (
        <div className="space-y-4">
          <SurfaceCard padding="md" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-ink-primary">
                <PlusCircle className="h-4 w-4 text-emerald-400" />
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
                className="w-full rounded-md border border-input bg-canvas p-2.5 font-sans text-xs text-ink-primary focus:outline-none"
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
              promotions.map((item) => (
                <SurfaceCard key={item.promotion_id} padding="md" className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-sans text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <span dir="ltr" className="font-mono text-cyan-accent">
                        {item.promotion_id}
                      </span>
                      <StatusBadge tone={item.status === "ACTIVE" ? "emerald" : "rose"}>
                        {localizePromotionStatus(item.status, isFa)}
                      </StatusBadge>
                      <StatusBadge tone="neutral">
                        {localizeSourceType(item.source_type, isFa)}
                      </StatusBadge>
                      <StatusBadge tone="neutral">
                        {localizeSensitivity(item.sensitivity, isFa)}
                      </StatusBadge>
                    </div>
                    {item.status === "ACTIVE" && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={rollingBackId === item.promotion_id}
                        onClick={() => void handleRollback(item.promotion_id)}
                        className="border-rose-500/40 text-rose-300 hover:bg-rose-500/15"
                      >
                        {rollingBackId === item.promotion_id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCcw className="h-3.5 w-3.5" />
                        )}
                        <span>{isFa ? "بازگردانی" : "Rollback"}</span>
                      </Button>
                    )}
                  </div>
                  <h4 dir="auto" className="text-start text-sm font-semibold text-ink-primary">
                    {item.subject}
                  </h4>
                  <p
                    dir="auto"
                    className="whitespace-pre-wrap rounded border border-border-subtle bg-canvas p-2.5 text-start text-xs text-ink-secondary"
                  >
                    {item.content}
                  </p>
                  <div className="flex flex-wrap justify-between gap-2 font-sans text-[10px] text-ink-muted">
                    <span>
                      {isFa ? "شناسه نقطه: " : "Point ID: "}
                      <span dir="ltr" className="font-mono">{item.qdrant_point_id}</span>
                    </span>
                    <span>
                      {isFa ? "زمان ارتقا: " : "Promoted: "}
                      <span dir="ltr" className="font-mono">{item.promoted_at}</span>
                    </span>
                    {item.rolled_back_at && (
                      <span className="text-rose-400">
                        {isFa ? "زمان بازگردانی: " : "Rolled back: "}
                        <span dir="ltr" className="font-mono">{item.rolled_back_at}</span>
                      </span>
                    )}
                  </div>
                </SurfaceCard>
              ))
            )}
          </div>
        </div>
      )}

      {subView === "RESOLVER" && (
        <div className="space-y-4">
          <SurfaceCard padding="md" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-ink-primary">
                <Layers className="h-4 w-4 text-violet-400" />
                {isFa
                  ? "بازرس بارگذاری تدریجی زمینه (حافظه برداری، ساختار کد و آرشیو آفلاین)"
                  : "Progressive Context Resolver (L0 / L1 / L2 + Provenance)"}
              </h3>
              <div className="flex items-center gap-1.5 font-sans text-xs">
                {(["L0", "L1", "L2"] as const).map((tier) => (
                  <button
                    key={tier}
                    type="button"
                    onClick={() => setCtxDepth(tier)}
                    className={`cursor-pointer rounded border px-2.5 py-1 ${
                      ctxDepth === tier
                        ? "border-violet-400/50 bg-violet-500/20 text-violet-200"
                        : "border-border-subtle text-ink-secondary"
                    }`}
                  >
                    {localizeDepthTier(tier, isFa)}
                  </button>
                ))}
              </div>
            </div>
            <form onSubmit={handleResolveContext} className="flex flex-col gap-2 sm:flex-row">
              <Input
                dir="auto"
                value={ctxQuery}
                onChange={(e) => setCtxQuery(e.target.value)}
                placeholder={
                  isFa
                    ? "پرسش معماری یا فنی را وارد کنید..."
                    : "Enter query to inspect resolved context..."
                }
                className="flex-1"
              />
              <Button type="submit" variant="outline" size="sm" disabled={isResolvingCtx}>
                {isResolvingCtx ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Search className="h-3.5 w-3.5" />
                )}
                <span>{isFa ? "استخراج زمینه" : "Resolve Context"}</span>
              </Button>
            </form>
          </SurfaceCard>

          {ctxResult && (
            <SurfaceCard padding="md" className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 font-sans text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge tone={ctxResult.retrieval_status === "grounded" ? "emerald" : "neutral"}>
                    {localizeRetrievalStatus(ctxResult.retrieval_status, isFa)}
                  </StatusBadge>
                  <StatusBadge tone="neutral">
                    {isFa
                      ? `عمق: ${localizeDepthTier(ctxResult.depth, true)}`
                      : `DEPTH: ${ctxResult.depth}`}
                  </StatusBadge>
                  <span className="text-ink-secondary tabular-nums">
                    {isFa
                      ? `حدود ${ctxResult.estimated_tokens} توکن`
                      : `~${ctxResult.estimated_tokens} tokens`}
                  </span>
                </div>
                <span className="text-ink-muted tabular-nums">
                  {isFa
                    ? `${ctxResult.items.length} منبع استنادی`
                    : `${ctxResult.items.length} provenance items`}
                </span>
              </div>

              <div className="space-y-2">
                {ctxResult.items.map((it, idx) => (
                  <div
                    key={idx}
                    className="space-y-1.5 rounded border border-border-subtle bg-canvas p-2.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-2">
                        <span className="shrink-0 rounded bg-cyan-950/60 px-1.5 py-0.5 font-sans text-[10px] font-medium text-cyan-accent">
                          {localizeSourceTier(it.source_tier, isFa)}
                        </span>
                        <span dir="ltr" className="truncate font-mono font-semibold text-cyan-accent">
                          {it.source_id}
                        </span>
                      </div>
                      <span className="shrink-0 font-sans text-emerald-400 tabular-nums">
                        {isFa
                          ? `امتیاز: ${(it.score * 100).toFixed(0)}٪`
                          : `Score: ${(it.score * 100).toFixed(0)}%`}
                      </span>
                    </div>
                    <p
                      dir="auto"
                      className="whitespace-pre-wrap text-start font-mono text-xs text-ink-secondary"
                    >
                      {it.excerpt}
                    </p>
                  </div>
                ))}
              </div>
            </SurfaceCard>
          )}
        </div>
      )}

      {subView === "HYBRID" && (
        <>
          <section className="azark-memory-header rounded-md border border-border-subtle bg-surface">
            <div className="flex items-center justify-between border-b border-border-subtle px-4 py-3">
              <div className="flex items-center gap-2.5">
                <Brain className="h-4 w-4 text-cyan-accent" />
                <div>
                  <h2 className="text-sm font-semibold text-ink-primary">
                    {isFa ? "نمایه دانش ترکیبی" : "HYBRID KNOWLEDGE INDEX"}
                  </h2>
                </div>
              </div>
              <StatusBadge tone="neutral" className="azark-memory-search-count">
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

            <div className="azark-memory-filterbar flex flex-col justify-between gap-3 p-3 md:flex-row md:items-center">
              <div
                className="flex items-center gap-1.5 overflow-x-auto"
                role="group"
                aria-label={isFa ? "فیلتر منبع حافظه" : "Filter memory source"}
              >
                {["ALL", "SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"].map((filter) => (
                  <Button
                    key={filter}
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-pressed={activeFilter === filter}
                    onClick={() => setActiveFilter(filter)}
                    className={`azark-memory-filter-button ${activeFilter === filter ? "is-active" : ""}`}
                  >
                    {localizeMemoryType(filter, isFa)}
                  </Button>
                ))}
              </div>

              <form onSubmit={handleSearch} className="azark-memory-search-form flex items-center gap-2">
                <div className="relative min-w-0 flex-1">
                  <Search
                    className="absolute start-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted"
                    aria-hidden="true"
                  />
                  <Input
                    type="search"
                    dir="auto"
                    aria-label={isFa ? "جستجو در حافظه ترکیبی" : "Search hybrid memory"}
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder={isFa ? "جستجو در حافظه..." : "Search memories..."}
                    className="azark-memory-search ps-9"
                  />
                </div>
                {searchQuery && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    onClick={clearSearch}
                    aria-label={isFa ? "پاک کردن جستجو" : "Clear memory search"}
                    title={isFa ? "پاک کردن جستجو" : "Clear search"}
                    className="azark-memory-clear-search"
                  >
                    <X className="h-4 w-4" />
                  </Button>
                )}
                <Button
                  type="submit"
                  variant="outline"
                  size="sm"
                  disabled={isSearching || !searchQuery.trim()}
                  className="azark-memory-query"
                >
                  {isSearching ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Search className="h-3.5 w-3.5" />
                  )}
                  {isSearching ? (isFa ? "در حال جستجو" : "Searching") : isFa ? "جستجو" : "Search"}
                </Button>
              </form>
            </div>
          </section>

          {searchError && (
            <InlineAlert message={searchError} onRetry={executeSearch} className="azark-memory-error" />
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
                hasSearched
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
              className="azark-memory-empty"
            />
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {filteredMemories.map((mem) => (
                <SurfaceCard
                  key={mem.id}
                  padding="md"
                  className="hud-panel rounded-md transition hover:border-cyan-accent/30"
                >
                  <div className="mb-2 flex items-center justify-between gap-2 font-sans text-[10px]">
                    <StatusBadge tone="neutral" className="azark-memory-type">
                      {localizeMemoryType(mem.type, isFa)}
                      {mem.store ? ` · ${localizeMemoryStore(mem.store, isFa)}` : ""}
                    </StatusBadge>
                    <StatusBadge tone="emerald">
                      {isFa
                        ? `شباهت ${(mem.similarity * 100).toFixed(0)}٪`
                        : `SIM ${(mem.similarity * 100).toFixed(0)}%`}
                    </StatusBadge>
                  </div>
                  <h3 dir="auto" className="mb-1.5 text-start text-xs font-bold text-foreground">
                    {mem.subject}
                  </h3>
                  <p
                    dir="auto"
                    className="rounded-sm border border-border-subtle bg-canvas p-2.5 text-start font-mono text-xs leading-relaxed text-ink-secondary"
                  >
                    {mem.content}
                  </p>
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 font-sans text-[10px] text-muted-foreground">
                    <span className="truncate">
                      {isFa ? "گره: " : "Node: "}
                      <span dir="ltr" className="font-mono">{mem.id}</span>
                    </span>
                    <span>
                      {isFa ? "به‌روزرسانی: " : "Updated: "}
                      <span dir="ltr" className="font-mono">{mem.updatedAt}</span>
                    </span>
                  </div>
                </SurfaceCard>
              ))}
            </div>
          )}

          <MemoryStatsBar subsystems={data?.subsystems} />
          <MemoryInjector onInject={handleInject} />
        </>
      )}
    </div>
  );
}
