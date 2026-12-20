"use client";

import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { motion } from "framer-motion";
import { toast } from "sonner";
import {
  BookOpen,
  CheckCircle2,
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
import { DataTable } from "@/components/data-table";
import { SearchCommand } from "@/components/search-command";
import { SegmentedControl } from "@/components/segmented-control";
import { SplitButton } from "@/components/split-button";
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
  const controlId = useId();
  const mcpTabId = `${controlId}-mcp-tab`;
  const skillsTabId = `${controlId}-skills-tab`;
  const stageTabId = `${controlId}-stage-tab`;
  const panelId = `${controlId}-panel`;

  const [section, setSection] = useState<WorkbenchSection>("MCP");
  const [isMatchCommandOpen, setIsMatchCommandOpen] = useState(false);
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
    async (query: string) => {
      const q = query.trim();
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
    [isFa, isMatching, matchTier]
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
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-canvas text-foreground">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border-subtle bg-surface px-4 py-2.5">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <SegmentedControl
            value={section}
            onChange={(value) => {
              if (value === "MCP" || value === "SKILLS" || value === "STAGE") {
                setSection(value);
              }
            }}
            selectionRole="tab"
            aria-label={isFa ? "نماهای کارگاه ابزارها" : "Workbench views"}
            options={[
              {
                value: "MCP",
                id: mcpTabId,
                controls: panelId,
                icon: <Plug className="h-3.5 w-3.5" aria-hidden="true" />,
                label: isFa ? `سرورهای MCP (${servers.length})` : `MCP Servers (${servers.length})`,
              },
              {
                value: "SKILLS",
                id: skillsTabId,
                controls: panelId,
                icon: <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />,
                label: isFa ? `مهارت‌ها (${skills.length})` : `Skills (${skills.length})`,
              },
              {
                value: "STAGE",
                id: stageTabId,
                controls: panelId,
                icon: <Orbit className="h-3.5 w-3.5" aria-hidden="true" />,
                label: isFa ? "صحنه اپراتور" : "Operator Stage",
              },
            ]}
          />

          <span className="hidden @3xl/workspace:inline-flex items-center gap-1.5 text-xs text-muted-foreground">
            <Info className="h-3.5 w-3.5 text-primary shrink-0" />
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
            <SplitButton
              label={probingAll ? (isFa ? "در حال بررسی" : "Probing") : (isFa ? "تست همه سرورها" : "Probe All")}
              icon={probingAll ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wrench className="h-4 w-4" />}
              groupLabel={isFa ? "عملیات MCP" : "MCP actions"}
              menuLabel={isFa ? "عملیات بیشتر MCP" : "More MCP actions"}
              primaryDisabled={probingAll || loading || servers.length === 0}
              onPrimary={() => void handleProbeAll()}
              items={[
                {
                  id: "reload-mcp",
                  label: isFa ? "بازخوانی ثبت MCP" : "Reload MCP registry",
                  description: isFa ? "ثبت سرورها را از مرجع واقعی بازخوانی می‌کند." : "Refresh the live server registry.",
                  icon: reloadingMcp ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />,
                  disabled: reloadingMcp,
                },
              ]}
              onSelect={(item) => {
                if (item.id === "reload-mcp") void handleReloadMcp();
              }}
            />
          ) : section === "SKILLS" ? (
            <SplitButton
              label={reloadingSkills ? (isFa ? "در حال بازخوانی" : "Reloading") : (isFa ? "بازخوانی ثبت" : "Reload Catalog")}
              icon={reloadingSkills ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              groupLabel={isFa ? "عملیات مهارت‌ها" : "Skills actions"}
              menuLabel={isFa ? "عملیات بیشتر مهارت‌ها" : "More skills actions"}
              primaryDisabled={reloadingSkills}
              onPrimary={() => void handleReloadSkills()}
              items={[
                {
                  id: "match-skills",
                  label: isFa ? "تطبیق مهارت‌ها با دستور" : "Match skills to prompt",
                  description: isFa ? "از تطبیق‌گر زنده کاتالوگ استفاده می‌کند." : "Open the live catalog matcher.",
                  icon: <Sparkles className="h-4 w-4" />,
                },
              ]}
              onSelect={(item) => {
                if (item.id === "match-skills") setIsMatchCommandOpen(true);
              }}
            />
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
        <div
          id={panelId}
          role="tabpanel"
          aria-labelledby={mcpTabId}
          tabIndex={0}
          className="grid min-h-0 flex-1 grid-cols-1 overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary @3xl/workspace:grid-cols-12"
        >
          <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b border-border-subtle p-3 @3xl/workspace:border-b-0 @3xl/workspace:border-e">
            <DataTable<RegisteredMcpServer>
              data={servers}
              loading={loading}
              selectable={false}
              pageSize={8}
              maxHeight={600}
              caption={isFa ? "ثبت سرورهای MCP" : "MCP server registry"}
              locale={isFa ? "fa" : "en"}
              getRowId={(server) => server.server_id}
              empty={<EmptyPlaceholder icon={<Plug className="h-5 w-5" />} title={isFa ? "سرور MCP ثبت نشده است" : "No MCP servers registered"} />}
              columns={[
                {
                  key: "server_id",
                  header: isFa ? "سرور" : "Server",
                  sortValue: (server) => server.server_id,
                  render: (server) => {
                    const selected = selectedServerId === server.server_id;
                    const probe = serverProbes[server.server_id];
                    return (
                      <button
                        type="button"
                        aria-current={selected ? "true" : undefined}
                        onClick={() => {
                          setSelectedServerId(server.server_id);
                          setToolFilter("");
                          if (!probe && probingServerId !== server.server_id) {
                            void handleProbeServer(server.server_id);
                          }
                        }}
                        className={`min-h-10 max-w-full rounded-md px-2 text-start font-mono text-xs font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                          selected ? "bg-primary/10 text-primary" : "text-foreground hover:bg-surface-elevated"
                        }`}
                      >
                        <span dir="ltr" className="block truncate">{server.server_id}</span>
                      </button>
                    );
                  },
                },
                {
                  key: "enabled",
                  header: isFa ? "ثبت" : "Registry",
                  render: (server) => (
                    <StatusBadge tone={server.enabled ? "emerald" : "neutral"}>
                      {server.enabled ? (isFa ? "فعال" : "Enabled") : (isFa ? "غیرفعال" : "Disabled")}
                    </StatusBadge>
                  ),
                },
                {
                  key: "transport",
                  header: isFa ? "انتقال" : "Transport",
                  render: (server) => <span dir="ltr" className="font-mono text-[11px]">{server.transport}</span>,
                  narrowHide: true,
                },
                {
                  key: "access",
                  header: isFa ? "دسترسی" : "Access",
                  render: (server) => (
                    <StatusBadge tone={server.read_only ? "emerald" : "amber"}>
                      {server.read_only ? (isFa ? "فقط‌خواندنی" : "Read-only") : (isFa ? "خواندن/نوشتن" : "Read/write")}
                    </StatusBadge>
                  ),
                  narrowHide: true,
                },
                {
                  key: "tools",
                  header: isFa ? "ابزارها" : "Tools",
                  render: (server) => {
                    const probe = serverProbes[server.server_id];
                    const probing = probingServerId === server.server_id;
                    if (probing) {
                      return (
                        <span className="inline-flex items-center gap-1 text-muted-foreground">
                          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                          {isFa ? "در حال بررسی" : "Probing"}
                        </span>
                      );
                    }
                    return probe?.status === "online" ? (
                      <StatusBadge tone="emerald">
                        {isFa ? `${probe.tools_count} ابزار` : `${probe.tools_count} tools`}
                      </StatusBadge>
                    ) : (
                      <StatusBadge tone={probe ? "rose" : "neutral"}>
                        {probe ? (isFa ? "ناموجود" : "Unavailable") : (isFa ? "بررسی‌نشده" : "Not probed")}
                      </StatusBadge>
                    );
                  },
                  narrowHide: true,
                },
              ]}
            />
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
                        <h3 dir="ltr" className="font-mono text-sm font-bold text-primary">
                          {selectedServer.server_id}
                        </h3>
                        <StatusBadge tone={selectedServer.read_only ? "emerald" : "amber"}>
                          {selectedServer.read_only
                            ? isFa ? "فقط‌خواندنی (ایمن)" : "READ-ONLY"
                            : isFa ? "تغییردهنده · گیت PolicyGate" : "RW · POLICY GATE"}
                        </StatusBadge>
                      </div>
                      <p dir="ltr" className="mt-1 font-mono text-[11px] text-muted-foreground">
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
                      <span className={selectedProbe.status === "online" ? "text-primary" : "text-accent-danger"}>
                        {selectedProbe.status === "online"
                          ? isFa
                            ? `متصل · ${selectedProbe.tools_count} ابزار آماده`
                            : `ONLINE · ${selectedProbe.tools_count} tools ready`
                          : isFa
                            ? "عدم دسترسی"
                            : "UNAVAILABLE"}
                      </span>
                      <span className="text-muted-foreground">{selectedProbe.latency_ms} ms</span>
                    </div>
                  )}
                </SurfaceCard>

                {selectedProbe?.error && (
                  <div className="flex items-start gap-2 rounded-lg border border-accent-danger/40 bg-accent-danger/10 p-3 font-mono text-xs text-accent-danger">
                    <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                    <span dir="ltr" className="break-words">{selectedProbe.error}</span>
                  </div>
                )}

                {selectedProbe && selectedProbe.tools.length > 0 && (
                  <div className="space-y-2.5">
                    <div className="relative">
                      <Search className="pointer-events-none absolute start-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                      <Input
                        dir="auto"
                        value={toolFilter}
                        onChange={(e) => setToolFilter(e.target.value)}
                        aria-label={isFa ? "فیلتر ابزارهای کشف‌شده" : "Filter discovered tools"}
                        placeholder={isFa ? "فیلتر بین ابزارهای این سرور..." : "Filter discovered tools..."}
                        className="ps-9 h-8 text-xs font-mono"
                      />
                    </div>

                    <DataTable<McpServerToolsResponse["tools"][number]>
                      data={filteredTools}
                      selectable={false}
                      pageSize={8}
                      caption={isFa ? "ابزارهای سرور MCP" : "MCP server tools"}
                      locale={isFa ? "fa" : "en"}
                      getRowId={(tool) => tool.name}
                      empty={isFa ? "ابزاری با این فیلتر پیدا نشد." : "No tools match this filter."}
                      columns={[
                        {
                          key: "name",
                          header: isFa ? "ابزار" : "Tool",
                          render: (tool) => <span dir="ltr" className="font-mono font-semibold text-primary">{tool.title || tool.name}</span>,
                        },
                        {
                          key: "description",
                          header: isFa ? "شرح" : "Description",
                          render: (tool) => <span dir="auto" className="line-clamp-2 text-xs text-muted-foreground">{tool.description || (isFa ? "شرح گزارش نشده" : "No description reported")}</span>,
                        },
                        {
                          key: "input",
                          header: isFa ? "پارامترها" : "Input fields",
                          render: (tool) => {
                            const properties =
                              tool.inputSchema &&
                              typeof tool.inputSchema === "object" &&
                              "properties" in tool.inputSchema &&
                              tool.inputSchema.properties &&
                              typeof tool.inputSchema.properties === "object"
                                ? Object.keys(tool.inputSchema.properties)
                                : [];
                            return (
                              <span dir="ltr" className="font-mono text-[10px] text-foreground" title={properties.join(", ")}>
                                {properties.length ? properties.join(", ") : (isFa ? "بدون فیلد" : "No fields")}
                              </span>
                            );
                          },
                          narrowHide: true,
                        },
                      ]}
                    />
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
        <div
          id={panelId}
          role="tabpanel"
          aria-labelledby={skillsTabId}
          tabIndex={0}
          className="flex min-h-0 flex-1 flex-col overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
        >
          {matchResult && (
            <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border-subtle bg-surface-subtle px-4 py-3 text-xs">
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                {isFa
                  ? `نتیجه (${matchResult.matched_count} مهارت · ~${matchResult.total_estimated_tokens} توکن):`
                  : `Result (${matchResult.matched_count} skills · ~${matchResult.total_estimated_tokens} tokens):`}
              </span>
              {matchResult.matched_skills.map((skill) => {
                const isBaseline = skill.match_reason === "baseline_priority";
                return (
                  <button
                    key={skill.name}
                    type="button"
                    onClick={() => void handleOpenSkill(skill.name)}
                    className={`inline-flex min-h-8 items-center gap-1.5 rounded-md border px-2 font-mono text-[11px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                      isBaseline
                        ? "border-border-strong bg-surface text-muted-foreground hover:text-foreground"
                        : "border-primary/50 bg-primary/10 text-primary"
                    }`}
                  >
                    <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                    <span>{skill.name}</span>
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

          {/* Master-Detail Split */}
          <div className="grid min-h-0 flex-1 grid-cols-1 @3xl/workspace:grid-cols-12 overflow-hidden">
            {/* Master Skill List */}
            <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b border-border-subtle p-3 @3xl/workspace:border-b-0 @3xl/workspace:border-e">
              <label className="mb-3 flex items-center gap-2 text-xs text-muted-foreground">
                <span>{isFa ? "فیلتر رده" : "Filter tier"}</span>
                <select
                  aria-label={isFa ? "فیلتر مهارت‌ها بر اساس رده" : "Filter skills by tier"}
                  value={tierFilter}
                  onChange={(event) => {
                    switch (event.currentTarget.value) {
                      case "all":
                      case "tiny":
                      case "fast":
                      case "deep":
                      case "agent":
                        setTierFilter(event.currentTarget.value);
                        break;
                    }
                  }}
                  className="min-h-10 min-w-0 flex-1 rounded-md border border-border-strong bg-surface px-2 text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <option value="all">{isFa ? "همه رده‌ها" : "All tiers"}</option>
                  <option value="tiny">tiny</option>
                  <option value="fast">fast</option>
                  <option value="deep">deep</option>
                  <option value="agent">agent</option>
                </select>
              </label>
              <DataTable<SkillSummary>
                data={filteredSkills}
                loading={loading}
                selectable={false}
                pageSize={8}
                maxHeight={600}
                caption={isFa ? "ثبت مهارت‌ها" : "Skills registry"}
                locale={isFa ? "fa" : "en"}
                getRowId={(skill) => skill.name}
                empty={isFa ? "مهارتی در این رده موجود نیست." : "No skills are available for this tier."}
                columns={[
                  {
                    key: "name",
                    header: isFa ? "مهارت" : "Skill",
                    sortValue: (skill) => skill.name,
                    render: (skill) => (
                      <button
                        type="button"
                        aria-current={selectedSkill?.name === skill.name ? "true" : undefined}
                        onClick={() => void handleOpenSkill(skill.name)}
                        className={`min-h-10 max-w-full rounded-md px-2 text-start font-mono text-xs font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                          selectedSkill?.name === skill.name
                            ? "bg-primary/10 text-primary"
                            : "text-foreground hover:bg-surface-elevated"
                        }`}
                      >
                        <span dir="ltr" className="block truncate">{skill.name}</span>
                      </button>
                    ),
                  },
                  {
                    key: "priority",
                    header: isFa ? "اولویت" : "Priority",
                    sortValue: (skill) => skill.priority,
                    numeric: true,
                    render: (skill) => <span className="font-mono tabular-nums">P{skill.priority}</span>,
                  },
                  {
                    key: "estimated_tokens",
                    header: isFa ? "توکن" : "Tokens",
                    sortValue: (skill) => skill.estimated_tokens,
                    numeric: true,
                    render: (skill) => <span className="font-mono tabular-nums">~{skill.estimated_tokens}</span>,
                  },
                  {
                    key: "tiers",
                    header: isFa ? "رده‌ها" : "Tiers",
                    render: (skill) => <span dir="ltr" className="font-mono text-[10px]">{skill.tiers.join(", ")}</span>,
                    narrowHide: true,
                  },
                  {
                    key: "description",
                    header: isFa ? "شرح" : "Description",
                    render: (skill) => <span dir="auto" title={skill.description} className="text-xs text-muted-foreground">{skill.description}</span>,
                    narrowHide: true,
                  },
                ]}
              />
            </div>

            {/* Skill Detail Reader */}
            <div className="@3xl/workspace:col-span-7 min-h-0 overflow-y-auto p-4">
              {loadingSkillName ? (
                <div className="flex items-center justify-center py-12 gap-2 font-mono text-xs text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin text-primary" />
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
                      <h3 dir="ltr" className="font-mono text-sm font-bold text-primary">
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
                    <p dir="auto" className="text-xs text-muted-foreground leading-relaxed">
                      {selectedSkill.description}
                    </p>
                    {selectedSkill.triggers.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1 pt-1 border-t border-border-subtle">
                        <span className="font-mono text-[10px] text-muted-foreground">
                          {isFa ? "کلیدواژه‌ها:" : "Triggers:"}
                        </span>
                        {selectedSkill.triggers.map((tr) => (
                          <span
                            key={tr}
                            className="rounded border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
                          >
                            {tr}
                          </span>
                        ))}
                      </div>
                    )}
                  </SurfaceCard>

                  <SurfaceCard padding="md" className="bg-surface border-border-subtle">
                    <div className="mb-2 flex items-center justify-between border-b border-border-subtle pb-1.5">
                      <span className="font-mono text-[10px] uppercase text-muted-foreground">
                        SKILL.md · {selectedSkill.source}
                      </span>
                      <ShieldCheck className="h-3.5 w-3.5 text-primary" />
                    </div>
                    <pre
                      dir="auto"
                      className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[11px] leading-6 text-muted-foreground"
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
        <div
          id={panelId}
          role="tabpanel"
          aria-labelledby={stageTabId}
          tabIndex={0}
          className="grid min-h-0 flex-1 grid-cols-1 overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary @3xl/workspace:grid-cols-12"
        >
          <div className="@3xl/workspace:col-span-5 min-h-0 overflow-y-auto border-b @3xl/workspace:border-b-0 @3xl/workspace:border-e border-border-subtle p-3">
            <ProceduralCoreStage />
          </div>
          <div className="@3xl/workspace:col-span-7 min-h-0 overflow-y-auto p-3">
            <PlaybookToolboxPanel />
          </div>
        </div>
      )}
      <SearchCommand
        open={isMatchCommandOpen}
        onOpenChange={setIsMatchCommandOpen}
        sections={[]}
        onQuerySubmit={handleMatchSubmit}
        querySubmitLabel={isFa ? "تطبیق با کاتالوگ زنده" : "Match against live Skills catalog"}
        isQuerySubmitting={isMatching}
        placeholder={isFa ? "یک دستور برای تطبیق مهارت‌ها وارد کنید…" : "Enter a prompt to match against the live skills catalog…"}
        hotkey={false}
        locale={isFa ? "fa" : "en"}
      >
        <SegmentedControl
          value={matchTier}
          onChange={(value) => {
            if (value === "tiny" || value === "fast" || value === "deep" || value === "agent") {
              setMatchTier(value);
            }
          }}
          aria-label={isFa ? "رده مدل برای تطبیق" : "Matching model tier"}
          options={[
            { value: "tiny", label: "tiny" },
            { value: "fast", label: "fast" },
            { value: "deep", label: "deep" },
            { value: "agent", label: "agent" },
          ]}
          fullWidth
          size="sm"
        />
      </SearchCommand>
    </div>
  );
}
