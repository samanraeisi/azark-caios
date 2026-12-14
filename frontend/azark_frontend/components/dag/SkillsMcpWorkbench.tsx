"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import { toast } from "sonner";
import {
  BookOpen,
  CheckCircle2,
  Cpu,
  Info,
  Loader2,
  Orbit,
  Plug,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Wrench,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import {
  fetchMcpServers,
  fetchSkillDetail,
  fetchSkillsCatalog,
  matchSkillsPrompt,
  probeMcpServerTools,
  reloadMcpServers,
  reloadSkillsCatalog,
  type McpServerToolsResponse,
  type RegisteredMcpServer,
  type SkillMatchResponse,
  type SkillSummary,
} from "@/services/skillsMcpApi";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyPlaceholder, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import ProceduralCoreStage from "@/components/operator/ProceduralCoreStage";
import PlaybookToolboxPanel from "@/components/operator/PlaybookToolboxPanel";

type WorkbenchSection = "MCP" | "SKILLS" | "STAGE";
type SkillTierFilter = "all" | "tiny" | "fast" | "deep" | "agent";

/**
 * Container-responsive Master-Detail studio for live MCP servers and SKILL.md modules.
 * Adapts cleanly via @container/workspace queries on laptop and ultrawide screens.
 */
export default function SkillsMcpWorkbench() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [section, setSection] = useState<WorkbenchSection>("MCP");
  const [servers, setServers] = useState<RegisteredMcpServer[]>([]);
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  // MCP Master-Detail state
  const [selectedServerId, setSelectedServerId] = useState<string | null>(null);
  const [probingServerId, setProbingServerId] = useState<string | null>(null);
  const [probingAll, setProbingAll] = useState<boolean>(false);
  const [serverProbes, setServerProbes] = useState<Record<string, McpServerToolsResponse>>({});
  const [toolFilter, setToolFilter] = useState<string>("");

  // Skills Master-Detail & Matcher state
  const [tierFilter, setTierFilter] = useState<SkillTierFilter>("all");
  const [selectedSkill, setSelectedSkill] = useState<SkillSummary | null>(null);
  const [loadingSkillName, setLoadingSkillName] = useState<string | null>(null);
  const [matchQuery, setMatchQuery] = useState<string>("");
  const [matchTier, setMatchTier] = useState<"tiny" | "fast" | "deep" | "agent">("agent");
  const [isMatching, setIsMatching] = useState<boolean>(false);
  const [matchResult, setMatchResult] = useState<SkillMatchResponse | null>(null);

  const [reloadingMcp, setReloadingMcp] = useState<boolean>(false);
  const [reloadingSkills, setReloadingSkills] = useState<boolean>(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [srvRes, skRes] = await Promise.all([fetchMcpServers(), fetchSkillsCatalog()]);
      const srvList = Array.isArray(srvRes.servers) ? srvRes.servers : [];
      const skList = Array.isArray(skRes.skills) ? skRes.skills : [];
      setServers(srvList);
      setSkills(skList);
      setSelectedServerId((prev) => prev || srvList[0]?.server_id || null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load live Skills/MCP catalog.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => { void loadAll(); }, 0);
    return () => clearTimeout(t);
  }, [loadAll]);

  const handleOpenSkill = useCallback(async (name: string) => {
    setLoadingSkillName(name);
    try {
      const detail = await fetchSkillDetail(name);
      setSelectedSkill(detail);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Failed to load SKILL.md.");
    } finally {
      setLoadingSkillName(null);
    }
  }, []);

  // Automatically load the first skill when entering the Skills tab if none is selected
  useEffect(() => {
    if (section === "SKILLS" && !selectedSkill && skills.length > 0 && !loadingSkillName) {
      const t = setTimeout(() => { void handleOpenSkill(skills[0].name); }, 0);
      return () => clearTimeout(t);
    }
  }, [section, selectedSkill, skills, loadingSkillName, handleOpenSkill]);

  const handleProbeServer = useCallback(
    async (serverId: string, silent = false) => {
      setSelectedServerId(serverId);
      setProbingServerId(serverId);
      try {
        const res = await probeMcpServerTools(serverId);
        setServerProbes((prev) => ({ ...prev, [serverId]: res }));
        if (!silent) {
          if (res.status === "online") {
            toast.success(
              isFa
                ? `${serverId}: ${res.tools_count} ابزار زنده کشف شد (${res.latency_ms}ms)`
                : `${serverId}: discovered ${res.tools_count} live tools (${res.latency_ms}ms)`
            );
          } else {
            toast.error(
              isFa
                ? `خطا در اتصال به ${serverId}: ${res.error || res.status}`
                : `${serverId} unavailable: ${res.error || res.status}`
            );
          }
        }
      } catch (err: unknown) {
        if (!silent) {
          toast.error(err instanceof Error ? err.message : "MCP probe failed.");
        }
      } finally {
        setProbingServerId(null);
      }
    },
    [isFa]
  );

  const handleProbeAll = useCallback(async () => {
    if (probingAll || servers.length === 0) return;
    setProbingAll(true);
    let onlineCount = 0;
    let totalTools = 0;
    try {
      for (const srv of servers) {
        if (!srv.enabled) continue;
        setProbingServerId(srv.server_id);
        const res = await probeMcpServerTools(srv.server_id);
        setServerProbes((prev) => ({ ...prev, [srv.server_id]: res }));
        if (res.status === "online") {
          onlineCount += 1;
          totalTools += res.tools_count;
        }
      }
      toast.success(
        isFa
          ? `بررسی کامل شد: ${onlineCount} سرور آنلاین با مجموع ${totalTools} ابزار زنده.`
          : `Probe complete: ${onlineCount} servers online (${totalTools} live tools).`
      );
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Batch MCP probe interrupted.");
    } finally {
      setProbingServerId(null);
      setProbingAll(false);
    }
  }, [isFa, probingAll, servers]);

  const handleReloadMcp = useCallback(async () => {
    setReloadingMcp(true);
    try {
      const res = await reloadMcpServers();
      setServerProbes({});
      toast.success(
        isFa
          ? `کانفیگ MCP بازخوانی شد (${res.total_servers} سرور).`
          : `MCP registry reloaded (${res.total_servers} servers).`
      );
      await loadAll();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "MCP reload failed.");
    } finally {
      setReloadingMcp(false);
    }
  }, [isFa, loadAll]);

  const handleReloadSkills = useCallback(async () => {
    setReloadingSkills(true);
    try {
      const res = await reloadSkillsCatalog();
      toast.success(
        isFa
          ? `${res.total} فایل SKILL.md از دیسک بازخوانی شد.`
          : `Reloaded ${res.total} SKILL.md files from disk.`
      );
      await loadAll();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Skills reload failed.");
    } finally {
      setReloadingSkills(false);
    }
  }, [isFa, loadAll]);

  const handleMatchSubmit = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      const q = matchQuery.trim();
      if (!q || isMatching) return;
      setIsMatching(true);
      try {
        const res = await matchSkillsPrompt(q, matchTier);
        setMatchResult(res);
        toast.success(
          isFa
            ? `${res.matched_count} مهارت برای این دستور انتخاب شد.`
            : `Selected ${res.matched_count} skill(s) for this prompt.`
        );
      } catch (err: unknown) {
        toast.error(err instanceof Error ? err.message : "Skill matching failed.");
      } finally {
        setIsMatching(false);
      }
    },
    [isFa, isMatching, matchQuery, matchTier]
  );

  const selectedServer = useMemo(
    () => servers.find((s) => s.server_id === selectedServerId) || null,
    [servers, selectedServerId]
  );

  const selectedProbe = selectedServer ? serverProbes[selectedServer.server_id] : undefined;

  const filteredTools = useMemo(() => {
    const list = selectedProbe?.tools || [];
    const q = toolFilter.trim().toLowerCase();
    if (!q) return list;
    return list.filter(
      (t) =>
        t.name.toLowerCase().includes(q) ||
        (t.description || "").toLowerCase().includes(q)
    );
  }, [selectedProbe, toolFilter]);

  const filteredSkills = useMemo(() => {
    if (tierFilter === "all") return skills;
    return skills.filter((s) => s.tiers.includes(tierFilter) || s.tiers.includes("all"));
  }, [skills, tierFilter]);

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#0A0A0C]">
      {/* Compact Sub-Header with Clear Two-Tab Switcher & Guided Purpose */}
      <div className="shrink-0 border-b border-border-subtle bg-surface px-4 py-2.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-border-subtle bg-canvas p-0.5">
            <button
              type="button"
              onClick={() => setSection("MCP")}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-mono text-xs transition-colors cursor-pointer ${
                section === "MCP"
                  ? "bg-cyan-accent/15 text-cyan-accent"
                  : "text-ink-secondary hover:text-ink-primary"
              }`}
            >
              <Plug className="h-3.5 w-3.5" />
              <span>{isFa ? `سرورهای MCP (${servers.length})` : `MCP Servers (${servers.length})`}</span>
            </button>
            <button
              type="button"
              onClick={() => setSection("SKILLS")}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-mono text-xs transition-colors cursor-pointer ${
                section === "SKILLS"
                  ? "bg-[#34D399]/15 text-[#34D399]"
                  : "text-ink-secondary hover:text-ink-primary"
              }`}
            >
              <BookOpen className="h-3.5 w-3.5" />
              <span>{isFa ? `مهارت‌ها (${skills.length})` : `Skills (${skills.length})`}</span>
            </button>
            <button
              type="button"
              onClick={() => setSection("STAGE")}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-mono text-xs transition-colors cursor-pointer ${
                section === "STAGE"
                  ? "bg-amber-400/15 text-amber-300"
                  : "text-ink-secondary hover:text-ink-primary"
              }`}
            >
              <Orbit className="h-3.5 w-3.5" />
              <span>{isFa ? "صحنه اپراتور" : "Operator Stage"}</span>
            </button>
          </div>

          <span className="hidden @3xl/workspace:inline-flex items-center gap-1.5 text-xs text-ink-muted">
            <Info className="h-3.5 w-3.5 text-cyan-accent shrink-0" />
            {section === "MCP"
              ? isFa
                ? "سرورهای MCP ابزارهای واقعی سیستم هستند (فایل، گیت، دیتابیس، کدبیس). روی هر سرور کلیک کن تا ابزارهایش کشف شود."
                : "MCP servers expose live capabilities (files, git, DBs, code graph). Select any server to inspect its live tools."
              : section === "SKILLS"
                ? isFa
                  ? "فایل‌های SKILL.md دستورالعمل‌های تخصصی مدل هستند که بر اساس نوع دستور و بودجه توکن خودکار فعال می‌شوند."
                  : "SKILL.md modules inject scoped operational playbooks into models based on triggers and token budgets."
                : isFa
                  ? "صحنه هندسی، تلاش ادغام، رده مدل، وضعیت بازبینی و حرارت GPU را نمایش می‌دهد؛ کتابچه‌ها قواعد نسخه‌دار و جعبه‌ابزار را نشان می‌دهند."
                  : "The geometry stage mirrors fusion effort, model tier, self-review gate, and GPU thermal state; playbooks expose versioned rules and toolbox assets."}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {section === "MCP" ? (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={probingAll || loading}
                onClick={() => void handleProbeAll()}
                className="h-7 gap-1.5 font-mono text-[11px]"
              >
                {probingAll ? <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-accent" /> : <Wrench className="h-3.5 w-3.5 text-cyan-accent" />}
                <span>{isFa ? "تست همه سرورها" : "Probe All"}</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={reloadingMcp}
                onClick={() => void handleReloadMcp()}
                className="h-7 gap-1.5 font-mono text-[11px]"
              >
                {reloadingMcp ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                <span>{isFa ? "بازخوانی" : "Reload"}</span>
              </Button>
            </>
          ) : section === "SKILLS" ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={reloadingSkills}
              onClick={() => void handleReloadSkills()}
              className="h-7 gap-1.5 font-mono text-[11px]"
            >
              {reloadingSkills ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5 text-[#34D399]" />}
              <span>{isFa ? "بازخوانی از دیسک" : "Reload Catalog"}</span>
            </Button>
          ) : null}
        </div>
      </div>

      {error && (
        <div className="p-3 shrink-0">
          <InlineAlert message={error} onRetry={() => void loadAll()} />
        </div>
      )}

      {/* ================================================================== */}
      {/* SECTION 1: MCP SERVERS MASTER-DETAIL                               */}
      {/* ================================================================== */}
      {section === "MCP" && (
        <div className="grid min-h-0 flex-1 grid-cols-1 @3xl/workspace:grid-cols-12 overflow-hidden">
          {/* Master List */}
          <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b @3xl/workspace:border-b-0 @3xl/workspace:border-e border-border-subtle p-3 space-y-1.5">
            {loading ? (
              <div className="flex items-center justify-center py-12 gap-2 font-mono text-xs text-ink-muted">
                <Loader2 className="h-4 w-4 animate-spin text-cyan-accent" />
                <span>{isFa ? "در حال دریافت سرورهای MCP..." : "Loading MCP servers..."}</span>
              </div>
            ) : (
              servers.map((srv) => {
                const probe = serverProbes[srv.server_id];
                const isSelected = selectedServerId === srv.server_id;
                const isProbing = probingServerId === srv.server_id;

                return (
                  <button
                    key={srv.server_id}
                    type="button"
                    onClick={() => {
                      setSelectedServerId(srv.server_id);
                      setToolFilter("");
                      if (!probe && !isProbing) {
                        void handleProbeServer(srv.server_id);
                      }
                    }}
                    className={`w-full rounded-lg border px-3 py-2.5 text-start transition-colors cursor-pointer ${
                      isSelected
                        ? "border-cyan-accent/60 bg-cyan-accent/10"
                        : "border-border-subtle bg-surface hover:border-border-strong"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span dir="ltr" className="truncate font-mono text-xs font-semibold text-ink-primary">
                        {srv.server_id}
                      </span>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {isProbing ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-accent" />
                        ) : probe ? (
                          <StatusBadge tone={probe.status === "online" ? "emerald" : "rose"}>
                            {probe.status === "online" ? `${probe.tools_count}` : "ERR"}
                          </StatusBadge>
                        ) : null}
                        <StatusBadge tone={srv.read_only ? "emerald" : "amber"}>
                          {srv.read_only ? "RO" : "RW"}
                        </StatusBadge>
                      </div>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-2 font-mono text-[10px] text-ink-muted">
                      <span dir="ltr" className="truncate">{srv.source_repo || srv.transport}</span>
                      <span className="shrink-0">{srv.transport}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {/* Detail Inspector */}
          <div className="@3xl/workspace:col-span-7 min-h-0 overflow-y-auto p-4 space-y-3">
            {!selectedServer ? (
              <EmptyPlaceholder
                icon={<Plug className="h-5 w-5" />}
                title={isFa ? "یک سرور MCP را از فهرست انتخاب کن" : "Select an MCP server from the list"}
              />
            ) : (
              <motion.div
                key={selectedServer.server_id}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.16 }}
                className="space-y-3"
              >
                <SurfaceCard padding="md" className="bg-surface border-border-subtle space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 dir="ltr" className="font-mono text-sm font-bold text-cyan-accent">
                          {selectedServer.server_id}
                        </h3>
                        <StatusBadge tone={selectedServer.read_only ? "emerald" : "amber"}>
                          {selectedServer.read_only
                            ? isFa ? "فقط‌خواندنی (ایمن)" : "READ-ONLY"
                            : isFa ? "تغییردهنده · گیت PolicyGate" : "RW · POLICY GATE"}
                        </StatusBadge>
                      </div>
                      <p dir="ltr" className="mt-1 font-mono text-[11px] text-ink-muted">
                        {selectedServer.source_repo || "local"} · transport: {selectedServer.transport}
                        {selectedServer.bridged_prefix ? ` · prefix: ${selectedServer.bridged_prefix}` : ""}
                      </p>
                    </div>

                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={probingServerId === selectedServer.server_id}
                      onClick={() => void handleProbeServer(selectedServer.server_id)}
                      className="azark-action-primary gap-1.5 font-mono text-xs"
                    >
                      {probingServerId === selectedServer.server_id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Wrench className="h-3.5 w-3.5" />
                      )}
                      <span>{isFa ? "کشف زنده ابزارها" : "Probe Live Tools"}</span>
                    </Button>
                  </div>

                  {selectedProbe && (
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 font-mono text-[11px] tabular-nums">
                      <span className={selectedProbe.status === "online" ? "text-[#34D399]" : "text-rose-accent"}>
                        {selectedProbe.status === "online"
                          ? isFa
                            ? `متصل · ${selectedProbe.tools_count} ابزار آماده`
                            : `ONLINE · ${selectedProbe.tools_count} tools ready`
                          : isFa
                            ? "عدم دسترسی"
                            : "UNAVAILABLE"}
                      </span>
                      <span className="text-ink-muted">{selectedProbe.latency_ms} ms</span>
                    </div>
                  )}
                </SurfaceCard>

                {selectedProbe?.error && (
                  <div className="flex items-start gap-2 rounded-lg border border-rose-accent/40 bg-rose-accent/10 p-3 font-mono text-xs text-rose-accent">
                    <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                    <span dir="ltr" className="break-words">{selectedProbe.error}</span>
                  </div>
                )}

                {selectedProbe && selectedProbe.tools.length > 0 && (
                  <div className="space-y-2.5">
                    <div className="relative">
                      <Search className="pointer-events-none absolute start-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-muted" />
                      <Input
                        dir="auto"
                        value={toolFilter}
                        onChange={(e) => setToolFilter(e.target.value)}
                        placeholder={isFa ? "فیلتر بین ابزارهای این سرور..." : "Filter discovered tools..."}
                        className="ps-9 h-8 text-xs font-mono"
                      />
                    </div>

                    <div dir="ltr" className="space-y-2">
                      {filteredTools.map((tool) => {
                        const props =
                          tool.inputSchema &&
                          typeof tool.inputSchema === "object" &&
                          "properties" in tool.inputSchema &&
                          tool.inputSchema.properties &&
                          typeof tool.inputSchema.properties === "object"
                            ? Object.keys(tool.inputSchema.properties as Record<string, unknown>)
                            : [];
                        return (
                          <SurfaceCard key={tool.name} padding="sm" className="bg-surface border-border-subtle space-y-1">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-mono text-xs font-semibold text-cyan-accent">
                                {tool.name}
                              </span>
                              {props.length > 0 && (
                                <span className="font-mono text-[10px] text-ink-muted">
                                  args: {props.slice(0, 4).join(", ")}
                                  {props.length > 4 ? ` +${props.length - 4}` : ""}
                                </span>
                              )}
                            </div>
                            {tool.description && (
                              <p className="text-xs leading-relaxed text-ink-secondary">
                                {tool.description}
                              </p>
                            )}
                          </SurfaceCard>
                        );
                      })}
                    </div>
                  </div>
                )}

                {!selectedProbe && probingServerId !== selectedServer.server_id && (
                  <EmptyPlaceholder
                    icon={<Wrench className="h-5 w-5" />}
                    title={isFa ? "برای مشاهده ابزارهای زنده کلیک کن" : "Run live probe to inspect tools"}
                    description={
                      isFa
                        ? "دکمه «کشف زنده ابزارها» یک هندشیک واقعی tools/list با سرور MCP برقرار می‌کند."
                        : "Click Probe Live Tools to execute a real tools/list handshake."
                    }
                  />
                )}
              </motion.div>
            )}
          </div>
        </div>
      )}

      {/* ================================================================== */}
      {/* SECTION 2: SKILLS ENGINE MASTER-DETAIL & LIVE MATCHER              */}
      {/* ================================================================== */}
      {section === "SKILLS" && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {/* Compact Interactive Skill Matcher Bar */}
          <div className="shrink-0 border-b border-border-subtle bg-surface-subtle px-4 py-3 space-y-2">
            <form onSubmit={(e) => void handleMatchSubmit(e)} className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-[220px] flex-1">
                <Sparkles className="pointer-events-none absolute start-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#34D399]" />
                <Input
                  dir="auto"
                  value={matchQuery}
                  onChange={(e) => setMatchQuery(e.target.value)}
                  placeholder={
                    isFa
                      ? "یک دستور واقعی بنویس (مثلاً: باگ گراف کدبیس را دیباگ کن) تا ببینی کدام SKILL.md فعال می‌شود..."
                      : "Enter any real task to test live SKILL.md trigger & token-budget selection..."
                  }
                  className="ps-9 h-8 text-xs"
                />
              </div>

              <div dir="ltr" className="flex items-center gap-1 font-mono text-[10px]">
                {(["tiny", "fast", "deep", "agent"] as const).map((tier) => (
                  <button
                    key={tier}
                    type="button"
                    onClick={() => setMatchTier(tier)}
                    className={`rounded border px-2 py-1 cursor-pointer transition-colors ${
                      matchTier === tier
                        ? "border-[#34D399]/60 bg-[#34D399]/15 text-[#34D399]"
                        : "border-border-subtle bg-surface text-ink-muted hover:text-ink-primary"
                    }`}
                  >
                    {tier}
                  </button>
                ))}
              </div>

              <Button
                type="submit"
                variant="outline"
                size="sm"
                disabled={isMatching || !matchQuery.trim()}
                className="h-8 azark-action-primary gap-1.5 font-mono text-xs"
              >
                {isMatching ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Cpu className="h-3.5 w-3.5" />}
                <span>{isFa ? "تست تطبیق" : "Test Match"}</span>
              </Button>
            </form>

            {matchResult && (
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                  {isFa
                    ? `نتیجه (${matchResult.matched_count} مهارت · ~${matchResult.total_estimated_tokens} توکن):`
                    : `Result (${matchResult.matched_count} skills · ~${matchResult.total_estimated_tokens}t):`}
                </span>
                {matchResult.matched_skills.map((sk) => {
                  const isBaseline = sk.match_reason === "baseline_priority";
                  return (
                    <button
                      key={sk.name}
                      type="button"
                      onClick={() => void handleOpenSkill(sk.name)}
                      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[11px] cursor-pointer ${
                        isBaseline
                          ? "border-border-strong bg-surface text-ink-secondary hover:text-ink-primary"
                          : "border-[#34D399]/50 bg-[#34D399]/15 text-[#34D399]"
                      }`}
                    >
                      <CheckCircle2 className="h-3 w-3" />
                      <span>{sk.name}</span>
                      <span className="text-[9px] opacity-80">
                        {isBaseline
                          ? isFa ? "(قانون پایه)" : "(baseline)"
                          : isFa ? "(تطبیق کلیدواژه)" : "(matched)"}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Master-Detail Split */}
          <div className="grid min-h-0 flex-1 grid-cols-1 @3xl/workspace:grid-cols-12 overflow-hidden">
            {/* Master Skill List */}
            <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b @3xl/workspace:border-b-0 @3xl/workspace:border-e border-border-subtle p-3 space-y-2">
              <div dir="ltr" className="flex flex-wrap items-center gap-1 pb-1 font-mono text-[10px]">
                {(["all", "tiny", "fast", "deep", "agent"] as const).map((tier) => (
                  <button
                    key={tier}
                    type="button"
                    onClick={() => setTierFilter(tier)}
                    className={`rounded border px-2 py-0.5 cursor-pointer transition-colors ${
                      tierFilter === tier
                        ? "border-cyan-accent/60 bg-cyan-accent/15 text-cyan-accent"
                        : "border-border-subtle bg-surface text-ink-muted hover:text-ink-primary"
                    }`}
                  >
                    {tier}
                  </button>
                ))}
              </div>

              {filteredSkills.map((sk) => {
                const isSelected = selectedSkill?.name === sk.name;
                return (
                  <button
                    key={sk.name}
                    type="button"
                    onClick={() => void handleOpenSkill(sk.name)}
                    className={`w-full rounded-lg border px-3 py-2.5 text-start transition-colors cursor-pointer ${
                      isSelected
                        ? "border-[#34D399]/60 bg-[#34D399]/10"
                        : "border-border-subtle bg-surface hover:border-border-strong"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span dir="ltr" className="truncate font-mono text-xs font-semibold text-ink-primary">
                        {sk.name}
                      </span>
                      <span className="shrink-0 font-mono text-[10px] text-ink-muted tabular-nums">
                        P{sk.priority} · ~{sk.estimated_tokens}t
                      </span>
                    </div>
                    <p dir="auto" className="mt-1 line-clamp-2 text-[11px] text-ink-secondary">
                      {sk.description}
                    </p>
                  </button>
                );
              })}
            </div>

            {/* Skill Detail Reader */}
            <div className="@3xl/workspace:col-span-7 min-h-0 overflow-y-auto p-4">
              {loadingSkillName ? (
                <div className="flex items-center justify-center py-12 gap-2 font-mono text-xs text-ink-muted">
                  <Loader2 className="h-4 w-4 animate-spin text-[#34D399]" />
                  <span>{isFa ? "در حال خواندن SKILL.md..." : "Loading SKILL.md..."}</span>
                </div>
              ) : !selectedSkill ? (
                <EmptyPlaceholder
                  icon={<BookOpen className="h-5 w-5" />}
                  title={isFa ? "یک مهارت را برای مشاهده جزئیات انتخاب کن" : "Select a skill to inspect"}
                />
              ) : (
                <motion.div
                  key={selectedSkill.name}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.16 }}
                  className="space-y-3"
                >
                  <SurfaceCard padding="md" className="bg-surface border-border-subtle space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 dir="ltr" className="font-mono text-sm font-bold text-[#34D399]">
                        {selectedSkill.name}
                      </h3>
                      <div dir="ltr" className="flex flex-wrap items-center gap-1.5">
                        <StatusBadge tone="neutral">P{selectedSkill.priority}</StatusBadge>
                        <StatusBadge tone="cyan">~{selectedSkill.estimated_tokens} tokens</StatusBadge>
                        {selectedSkill.tiers.map((t) => (
                          <StatusBadge key={t} tone="emerald">{t}</StatusBadge>
                        ))}
                      </div>
                    </div>
                    <p dir="auto" className="text-xs text-ink-secondary leading-relaxed">
                      {selectedSkill.description}
                    </p>
                    {selectedSkill.triggers.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1 pt-1 border-t border-border-subtle">
                        <span className="font-mono text-[10px] text-ink-muted">
                          {isFa ? "کلیدواژه‌ها:" : "Triggers:"}
                        </span>
                        {selectedSkill.triggers.map((tr) => (
                          <span
                            key={tr}
                            className="rounded border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[10px] text-ink-secondary"
                          >
                            {tr}
                          </span>
                        ))}
                      </div>
                    )}
                  </SurfaceCard>

                  <SurfaceCard padding="md" className="bg-surface border-border-subtle">
                    <div className="mb-2 flex items-center justify-between border-b border-border-subtle pb-1.5">
                      <span className="font-mono text-[10px] uppercase text-ink-muted">
                        SKILL.md · {selectedSkill.source}
                      </span>
                      <ShieldCheck className="h-3.5 w-3.5 text-[#34D399]" />
                    </div>
                    <pre
                      dir="auto"
                      className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[11px] leading-6 text-ink-secondary"
                    >
                      {selectedSkill.body || "(Empty SKILL.md body)"}
                    </pre>
                  </SurfaceCard>
                </motion.div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ================================================================== */}
      {/* SECTION 3: PARAMETRIC OPERATOR STAGE + PLAYBOOK TOOLBOX             */}
      {/* ================================================================== */}
      {section === "STAGE" && (
        <div className="grid min-h-0 flex-1 grid-cols-1 @3xl/workspace:grid-cols-12 overflow-hidden">
          <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b @3xl/workspace:border-b-0 @3xl/workspace:border-e border-border-subtle p-3">
            <ProceduralCoreStage />
          </div>
          <div className="@3xl/workspace:col-span-7 min-h-0 overflow-y-auto p-3">
            <PlaybookToolboxPanel />
          </div>
        </div>
      )}
    </div>
  );
}
