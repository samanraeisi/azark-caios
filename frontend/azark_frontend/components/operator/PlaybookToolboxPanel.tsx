"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Layers,
  Loader2,
  Lock,
  RefreshCw,
  Search,
  ShieldCheck,
  Wrench,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { ActionButton, StatusBadge } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
import { bffFetch } from "@/lib/bff/clientFetch";
import { fetchSkillsCatalog, type SkillSummary } from "@/services/skillsMcpApi";

interface LocalizedText {
  en: string;
  fa: string;
}

interface PlaybookEntry {
  id: string;
  skillName: string;
  title: LocalizedText;
  summary: LocalizedText;
  version: string;
  checklist: LocalizedText[];
  assets: string[];
}

const PLAYBOOKS: PlaybookEntry[] = [
  {
    id: "surgical_patch_delivery",
    skillName: "surgical_patch_discipline",
    title: { en: "Surgical Patch Delivery", fa: "تحویل وصله جراحی" },
    summary: {
      en: "Minimal, reviewable edits with explicit scope and a clean rollback path.",
      fa: "تغییرات حداقلی و قابل‌بازبینی با دامنه مشخص و مسیر بازگشت تمیز.",
    },
    version: "v1.3.0",
    checklist: [
      { en: "Patch touches only the declared files and symbols.", fa: "وصله فقط فایل‌ها و نمادهای اعلام‌شده را تغییر دهد." },
      { en: "No secret, token, or private path is written to the repo.", fa: "هیچ راز، توکن یا مسیر خصوصی در مخزن نوشته نشود." },
      { en: "Rollback path is documented before handoff.", fa: "مسیر بازگشت پیش از تحویل مستند شود." },
    ],
    assets: ["scripts/verify_patch.sh", "templates/patch_summary.md"],
  },
  {
    id: "verification_gate",
    skillName: "verification_before_completion",
    title: { en: "Verification Before Completion", fa: "اعتبارسنجی پیش از اتمام" },
    summary: {
      en: "Fresh execution evidence is mandatory before any completion claim.",
      fa: "شواهد اجرای تازه پیش از هر ادعای اتمام الزامی است.",
    },
    version: "v1.1.0",
    checklist: [
      { en: "Verification command ran after the final edit.", fa: "دستور اعتبارسنجی پس از آخرین ویرایش اجرا شده است." },
      { en: "Exit code and response payload were inspected.", fa: "کد خروج و بدنه پاسخ بررسی شده است." },
      { en: "Exact observed numbers are reported candidly.", fa: "اعداد مشاهده‌شده دقیق و صادقانه گزارش شده‌اند." },
    ],
    assets: ["scripts/run_verify.sh", "templates/evidence_log.md"],
  },
  {
    id: "local_fusion_effort",
    skillName: "local_fusion_routing",
    title: { en: "Local Fusion Effort Budget", fa: "بودجه تلاش ادغام محلی" },
    summary: {
      en: "Single, cascade, and serialized critique routing before waking the 27B teacher.",
      fa: "مسیریابی تک‌مرحله‌ای، آبشاری و نقد سریالی پیش از بیدار کردن استاد ۲۷B.",
    },
    version: "v1.0.0",
    checklist: [
      { en: "Single pass was attempted on the warmed local model.", fa: "پاس تک‌مرحله‌ای روی مدل محلی گرم امتحان شده است." },
      { en: "Cross-family judge blocked unnecessary 27B wakeups.", fa: "داور خانوادگی از بیدار کردن غیرضروری ۲۷B جلوگیری کرده است." },
      { en: "High-risk patches used serialized critique.", fa: "وصله‌های پرریسک از نقد سریالی استفاده کرده‌اند." },
    ],
    assets: ["scripts/fusion_route_probe.py", "templates/escalation_record.md"],
  },
  {
    id: "playbook_self_repair",
    skillName: "playbook_self_repair",
    title: { en: "Playbook Self-Repair", fa: "خودترمیم کتابچه" },
    summary: {
      en: "Recurring mistakes become versioned rule patches, not ad-hoc chat fixes.",
      fa: "خطاهای تکرارشونده به وصله قاعده نسخه‌دار تبدیل می‌شوند، نه اصلاح موردی چت.",
    },
    version: "v1.0.0",
    checklist: [
      { en: "Recurring failure trace is attached as evidence.", fa: "ردیابی خطای تکرارشونده به‌عنوان شاهد پیوست شده است." },
      { en: "Proposed rule patch is versioned and scoped.", fa: "وصله قاعده پیشنهادی نسخه‌دار و محدود است." },
      { en: "Owner approval is recorded under AZK-R15 before activation.", fa: "تأیید مالک تحت AZK-R15 پیش از فعال‌سازی ثبت شده است." },
    ],
    assets: ["scripts/playbook_lint.py", "templates/playbook_rule_patch.md"],
  },
  {
    id: "distillation_promotion",
    skillName: "distillation_pipeline_ops",
    title: { en: "Distillation Promotion Gate", fa: "دروازه ارتقای تقطیر" },
    summary: {
      en: "Training and evaluation evidence must clear AZK-R15 before student promotion.",
      fa: "شواهد آموزش و ارزیابی باید پیش از ارتقای دانش‌آموز دروازه AZK-R15 را عبور کنند.",
    },
    version: "v1.2.0",
    checklist: [
      { en: "Benchmark suite covers persian_chat, tool_json, and security_guard.", fa: "مجموعه بنچمارک فارسی‌چت، ابزار‌جیسون و محافظ امنیتی را پوشش می‌دهد." },
      { en: "Gate result is passed_gate=true with real candidate scores.", fa: "نتیجه دروازه با امتیازهای واقعی کاندید برابر true است." },
      { en: "Owner confirmation is explicit, never auto-approved.", fa: "تأیید مالک صریح است و هرگز خودکار تأیید نمی‌شود." },
    ],
    assets: ["scripts/eval_gate.py", "templates/promotion_manifest.md"],
  },
];

interface LivePlaybookRule {
  rule_id?: string;
  description?: string;
  check?: string;
  required?: boolean;
  enabled?: boolean;
}

interface LivePlaybook {
  playbook_id?: string;
  id?: string;
  title?: string;
  version?: number;
  rules?: LivePlaybookRule[];
  toolbox_asset_ids?: string[];
  read_only?: boolean;
  seed?: boolean;
}

interface PatchProposal {
  proposal_id?: string;
  id?: string;
  playbook_id?: string;
  base_version?: number;
  failure_reason?: string;
  suggested_rule?: LivePlaybookRule;
  status?: string;
  approval_policy?: string;
  created_at?: string;
  approved_at?: string | null;
}

interface KiwixMatch {
  archive?: string;
  title?: string;
}

interface KiwixSearchResponse {
  query?: string;
  archives_searched?: number;
  matches?: KiwixMatch[];
  article_title?: string;
  article_excerpt?: string;
}

function normalizeLivePlaybooks(value: unknown): LivePlaybook[] {
  const source = Array.isArray(value)
    ? value
    : value && typeof value === "object" && Array.isArray((value as { playbooks?: unknown }).playbooks)
      ? (value as { playbooks: unknown[] }).playbooks
      : value && typeof value === "object" && Array.isArray((value as { items?: unknown }).items)
        ? (value as { items: unknown[] }).items
        : [];
  return source.filter((item): item is LivePlaybook => Boolean(item && typeof item === "object"));
}

function normalizePatchProposals(value: unknown): PatchProposal[] {
  const source = Array.isArray(value)
    ? value
    : value && typeof value === "object" && Array.isArray((value as { patches?: unknown }).patches)
      ? (value as { patches: unknown[] }).patches
      : value && typeof value === "object" && Array.isArray((value as { items?: unknown }).items)
        ? (value as { items: unknown[] }).items
        : value && typeof value === "object" && Array.isArray((value as { proposals?: unknown }).proposals)
          ? (value as { proposals: unknown[] }).proposals
          : [];
  return source.filter((item): item is PatchProposal => Boolean(item && typeof item === "object"));
}

function isPendingProposal(proposal: PatchProposal): boolean {
  return proposal.status !== "approved";
}

/**
 * Bilingual Playbook and Toolbox inspector that unifies live SKILL.md metadata
 * with the curated self-review checklist and owner-gated rule mutation policy.
 */
export default function PlaybookToolboxPanel({ className }: { className?: string }) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [fallback, setFallback] = useState<boolean>(false);
  const [selectedId, setSelectedId] = useState<string>(PLAYBOOKS[0].id);
  const [livePlaybooks, setLivePlaybooks] = useState<LivePlaybook[]>([]);
  const [liveFallback, setLiveFallback] = useState<boolean>(false);
  const [patches, setPatches] = useState<PatchProposal[]>([]);
  const [patchesFallback, setPatchesFallback] = useState<boolean>(false);
  const [patchConfirmation, setPatchConfirmation] = useState<Record<string, boolean>>({});
  const [approvingId, setApprovingId] = useState<string | null>(null);
  const [patchError, setPatchError] = useState<string | null>(null);
  const [kiwixQuery, setKiwixQuery] = useState<string>("");
  const [kiwixBook, setKiwixBook] = useState<string>("");
  const [kiwixLoading, setKiwixLoading] = useState<boolean>(false);
  const [kiwixResult, setKiwixResult] = useState<KiwixSearchResponse | null>(null);
  const [kiwixError, setKiwixError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    const [skillsResult, playbookResult, patchResult] = await Promise.allSettled([
      fetchSkillsCatalog(),
      bffFetch<unknown>("/api/playbooks", { method: "GET" }),
      bffFetch<unknown>("/api/playbooks/patches", { method: "GET" }),
    ]);

    if (skillsResult.status === "fulfilled") {
      setSkills(
        Array.isArray(skillsResult.value.skills) ? skillsResult.value.skills : []
      );
      setFallback(false);
    } else {
      setSkills([]);
      setFallback(true);
    }

    if (playbookResult.status === "fulfilled") {
      setLivePlaybooks(normalizeLivePlaybooks(playbookResult.value));
      setLiveFallback(false);
    } else {
      setLivePlaybooks([]);
      setLiveFallback(true);
    }

    if (patchResult.status === "fulfilled") {
      setPatches(normalizePatchProposals(patchResult.value));
      setPatchesFallback(false);
    } else {
      setPatches([]);
      setPatchesFallback(true);
    }

    setLoading(false);
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      void load();
    }, 0);
    return () => clearTimeout(timer);
  }, [load]);

  const liveSkillMap = useMemo(() => {
    const map = new Map<string, SkillSummary>();
    for (const skill of skills) map.set(skill.name, skill);
    return map;
  }, [skills]);

  const liveCount = useMemo(
    () => PLAYBOOKS.filter((playbook) => liveSkillMap.has(playbook.skillName)).length,
    [liveSkillMap]
  );

  const selected = useMemo(
    () => PLAYBOOKS.find((playbook) => playbook.id === selectedId) ?? PLAYBOOKS[0],
    [selectedId]
  );

  const selectedLiveSkill = liveSkillMap.get(selected.skillName) ?? null;

  const pendingPatches = useMemo(
    () => patches.filter((proposal) => isPendingProposal(proposal)),
    [patches]
  );

  const handleApprovePatch = useCallback(
    async (proposalId: string) => {
      if (!proposalId || !patchConfirmation[proposalId]) return;
      setApprovingId(proposalId);
      setPatchError(null);
      try {
        await bffFetch<unknown>(
          `/api/playbooks/patches/${encodeURIComponent(proposalId)}/approve`,
          {
            method: "POST",
            body: JSON.stringify({ owner_approved: true, approval_policy: "AZK-R15" }),
          }
        );
        setPatchConfirmation((previous) => ({ ...previous, [proposalId]: false }));
        const refreshed = await bffFetch<unknown>("/api/playbooks/patches", { method: "GET" });
        setPatches(normalizePatchProposals(refreshed));
        setPatchesFallback(false);
      } catch (err) {
        setPatchError(
          err instanceof Error
            ? err.message
            : isFa
              ? "تأیید وصله ناموفق بود."
              : "Patch approval failed."
        );
      } finally {
        setApprovingId(null);
      }
    },
    [patchConfirmation, isFa]
  );

  const handleKiwixSearch = useCallback(async () => {
    const query = kiwixQuery.trim();
    if (!query) {
      setKiwixError(isFa ? "عبارت جستجو را وارد کنید." : "Enter a search query.");
      return;
    }
    setKiwixLoading(true);
    setKiwixError(null);
    try {
      const params = new URLSearchParams({ q: query, limit: "6", include_excerpt: "true" });
      if (kiwixBook.trim()) params.set("book", kiwixBook.trim());
      const response = await bffFetch<KiwixSearchResponse>(
        `/api/knowledge/kiwix/search?${params.toString()}`,
        { method: "GET" }
      );
      setKiwixResult(response ?? null);
    } catch (err) {
      setKiwixResult(null);
      setKiwixError(
        err instanceof Error
          ? err.message
          : isFa
            ? "جستجوی مستندات محلی ناموفق بود."
            : "Local DevDocs search failed."
      );
    } finally {
      setKiwixLoading(false);
    }
  }, [kiwixQuery, kiwixBook, isFa]);

  return (
    <div
      dir={isFa ? "rtl" : "ltr"}
      className={cn(
        "flex min-h-0 flex-col gap-3 rounded-xl border border-border-subtle bg-surface p-3 text-foreground",
        className
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <BookOpen className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
          <div>
            <h3 className="text-xs font-semibold text-foreground">
              {isFa ? "کتابخانه کتابچه و جعبه‌ابزار" : "Playbook & Toolbox Inspector"}
            </h3>
            <p className="text-[10px] text-muted-foreground">
              {isFa
                ? "گردش‌کارهای نسخه‌دار با چک‌لیست بازبینی پیش از تحویل"
                : "Versioned workflows with pre-delivery self-review"}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          <StatusBadge
            tone={fallback || liveFallback || patchesFallback ? "amber" : loading ? "neutral" : "emerald"}
          >
            {fallback || liveFallback || patchesFallback ? (
              <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
            ) : loading ? (
              <Loader2 className="h-3 w-3 shrink-0 animate-spin" aria-hidden="true" />
            ) : (
              <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
            )}
            <span>
              {fallback || liveFallback || patchesFallback
                ? isFa
                  ? "کاتالوگ بازگشتی"
                  : "CATALOG FALLBACK"
                : loading
                  ? isFa
                    ? "در حال بارگذاری"
                    : "LOADING"
                  : isFa
                    ? `زنده ${liveCount}/${PLAYBOOKS.length}`
                    : `LIVE ${liveCount}/${PLAYBOOKS.length}`}
            </span>
          </StatusBadge>
          <ActionButton
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => void load()}
            disabled={loading}
            aria-label={isFa ? "بازخوانی کتابچه‌ها" : "Refresh playbooks"}
            title={isFa ? "بازخوانی کتابچه‌ها" : "Refresh playbooks"}
            className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} aria-hidden="true" />
          </ActionButton>
        </div>
      </div>

      <div className="flex items-start gap-2 rounded-lg border border-accent-warning/35 bg-accent-warning/10 p-2.5 text-[11px] text-accent-warning">
        <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent-warning" aria-hidden="true" />
        <span>
          {isFa
            ? "تغییر قواعد کتابچه فقط با تأیید صریح مالک تحت AZK-R15 اعمال می‌شود؛ اصلاح موردی چت مجاز نیست."
            : "Playbook rule mutations require explicit owner approval under AZK-R15; ad-hoc chat patches are not accepted."}
        </span>
      </div>

      <div className="grid min-h-0 grid-cols-1 gap-3 md:grid-cols-5">
        <div className="min-h-0 space-y-1.5 md:col-span-2">
          {loading && skills.length === 0 ? (
            <div className="flex items-center justify-center gap-2 rounded-lg border border-border-subtle bg-canvas p-6 text-xs text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden="true" />
              <span>{isFa ? "در حال بارگذاری کتابچه‌ها..." : "Loading playbooks..."}</span>
            </div>
          ) : (
            PLAYBOOKS.map((playbook) => {
              const live = liveSkillMap.has(playbook.skillName);
              const isSelected = selected.id === playbook.id;
              return (
                <button
                  key={playbook.id}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => setSelectedId(playbook.id)}
                  className={cn(
                    "w-full rounded-lg border px-3 py-2.5 text-start transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                    isSelected
                      ? "border-primary bg-primary/10"
                      : "border-border-subtle bg-canvas hover:border-border-strong hover:bg-surface-elevated/60"
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-xs font-medium text-foreground">
                      {isFa ? playbook.title.fa : playbook.title.en}
                    </span>
                    <StatusBadge tone={live ? "emerald" : "neutral"}>
                      {live ? (
                        <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                      ) : (
                        <Layers className="h-3 w-3 shrink-0" aria-hidden="true" />
                      )}
                      <span>{live ? (isFa ? "زنده" : "LIVE") : isFa ? "پایه" : "BASE"}</span>
                    </StatusBadge>
                  </div>
                  <div className="mt-1 flex items-center justify-between gap-2 font-mono text-[10px] text-muted-foreground">
                    <span dir="ltr" className="truncate">{playbook.skillName}</span>
                    <span dir="ltr">{playbook.version}</span>
                  </div>
                </button>
              );
            })
          )}

          <div className="mt-2 rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-medium text-foreground">
                <BookOpen className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span>{isFa ? "رجیستری زنده کتابچه‌ها" : "Live Playbook Registry"}</span>
              </div>
              <StatusBadge tone={liveFallback ? "amber" : "emerald"}>
                {liveFallback ? (
                  <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
                ) : (
                  <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                )}
                <span>
                  {liveFallback
                    ? isFa
                      ? "آفلاین"
                      : "OFFLINE"
                    : isFa
                      ? `${livePlaybooks.length} ثبت‌شده`
                      : `${livePlaybooks.length} LIVE`}
                </span>
              </StatusBadge>
            </div>
            {liveFallback ? (
              <p className="text-[10px] leading-relaxed text-accent-warning">
                {isFa
                  ? "رجیستری زنده در دسترس نیست؛ نمای پایه بالا نمایش داده می‌شود."
                  : "Live registry unavailable; the curated base view above is shown."}
              </p>
            ) : livePlaybooks.length === 0 ? (
              <p className="text-[10px] text-muted-foreground">
                {isFa ? "هیچ کتابچه زنده‌ای ثبت نشده است." : "No live playbooks registered yet."}
              </p>
            ) : (
              <ul className="space-y-1.5">
                {livePlaybooks.map((playbook, index) => {
                  const id = String(playbook.playbook_id ?? playbook.id ?? `playbook-${index}`);
                  const ruleCount = Array.isArray(playbook.rules) ? playbook.rules.length : 0;
                  return (
                    <li
                      key={id}
                      className="flex items-center justify-between gap-2 rounded border border-border-subtle bg-surface px-2 py-1.5"
                    >
                      <div className="min-w-0">
                        <div className="truncate text-[11px] text-foreground">
                          {playbook.title || id}
                        </div>
                        <div dir="ltr" className="truncate font-mono text-[9px] text-muted-foreground">
                          {id}
                        </div>
                      </div>
                      <div dir="ltr" className="flex shrink-0 items-center gap-1 font-mono text-[9px] text-foreground">
                        <span className="rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5">v{playbook.version ?? 1}</span>
                        <span className="rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5">{ruleCount} rules</span>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>

        <div className="min-h-0 space-y-3 md:col-span-3">
          <div className="rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Layers className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span className="text-xs font-semibold text-foreground">
                  {isFa ? selected.title.fa : selected.title.en}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <StatusBadge tone="neutral">{selected.version}</StatusBadge>
                <StatusBadge tone={selectedLiveSkill ? "emerald" : "amber"}>
                  {selectedLiveSkill ? (
                    <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                  ) : (
                    <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
                  )}
                  <span>
                    {selectedLiveSkill
                      ? isFa
                        ? "SKILL.md زنده"
                        : "LIVE SKILL.md"
                      : isFa
                        ? "تعریف پایه"
                        : "BASE DEFINITION"}
                  </span>
                </StatusBadge>
              </div>
            </div>
            <p className="mt-2 text-[11px] leading-relaxed text-ink-secondary">
              {selectedLiveSkill?.description ||
                (isFa ? selected.summary.fa : selected.summary.en)}
            </p>
            <div dir="ltr" className="mt-2 flex flex-wrap items-center gap-1 font-mono text-[10px] text-muted-foreground">
              <span className="text-ink-secondary">{selected.skillName}</span>
              {selectedLiveSkill && (
                <>
                  <span>· P{selectedLiveSkill.priority}</span>
                  <span>· ~{selectedLiveSkill.estimated_tokens}t</span>
                </>
              )}
            </div>
          </div>

          <div className="rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="mb-2 flex items-center gap-2 text-xs font-medium text-foreground">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
              <span>{isFa ? "چک‌لیست بازبینی پیش از تحویل" : "Pre-Delivery Self-Review Checklist"}</span>
            </div>
            <ul className="space-y-1.5">
              {selected.checklist.map((item, index) => (
                <li key={index} className="flex items-start gap-2 text-[11px] text-ink-secondary">
                  <span className="mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-primary/50 bg-primary/10 text-[9px] font-semibold text-primary tabular-nums">
                    {index + 1}
                  </span>
                  <span className="leading-relaxed">{isFa ? item.fa : item.en}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="mb-2 flex items-center gap-2 text-xs font-medium text-foreground">
              <Wrench className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
              <span>{isFa ? "دارایی‌های جعبه‌ابزار" : "Linked Toolbox Assets"}</span>
            </div>
            <div dir="ltr" className="flex flex-wrap gap-1.5">
              {selected.assets.map((asset) => (
                <span
                  key={asset}
                  className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface px-2 py-1 font-mono text-[10px] text-foreground"
                >
                  <Layers className="h-3 w-3 shrink-0 text-primary" aria-hidden="true" />
                  {asset}
                </span>
              ))}
            </div>
          </div>

          <div className="rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-medium text-foreground">
                <Lock className="h-3.5 w-3.5 shrink-0 text-accent-warning" aria-hidden="true" />
                <span>{isFa ? "پیشنهادهای وصله AZK-R15" : "AZK-R15 Patch Proposals"}</span>
              </div>
              <StatusBadge tone={patchesFallback ? "amber" : pendingPatches.length > 0 ? "amber" : "emerald"}>
                {patchesFallback ? (
                  <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
                ) : pendingPatches.length > 0 ? (
                  <Lock className="h-3 w-3 shrink-0" aria-hidden="true" />
                ) : (
                  <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
                )}
                <span>
                  {patchesFallback
                    ? isFa
                      ? "آفلاین"
                      : "OFFLINE"
                    : isFa
                      ? `${pendingPatches.length} در انتظار`
                      : `${pendingPatches.length} PENDING`}
                </span>
              </StatusBadge>
            </div>
            {patchError && (
              <div
                role="alert"
                className="mb-2 flex items-start gap-2 rounded border border-accent-danger/40 bg-accent-danger/10 p-2 text-[10px] text-accent-danger"
              >
                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                <span>{patchError}</span>
              </div>
            )}
            {patchesFallback ? (
              <p className="text-[10px] leading-relaxed text-accent-warning">
                {isFa
                  ? "رجیستری وصله در دسترس نیست؛ نمای پایه نمایش داده می‌شود."
                  : "Patch registry unavailable; the curated base view is shown."}
              </p>
            ) : pendingPatches.length === 0 ? (
              <p className="text-[10px] text-muted-foreground">
                {isFa
                  ? "هیچ پیشنهاد وصله‌ای در انتظار تأیید مالک نیست."
                  : "No patch proposals are awaiting owner approval."}
              </p>
            ) : (
              <ul className="space-y-2">
                {pendingPatches.map((proposal) => {
                  const proposalId = String(proposal.proposal_id ?? proposal.id ?? "");
                  const confirmed = Boolean(patchConfirmation[proposalId]);
                  const approving = approvingId === proposalId;
                  return (
                    <li
                      key={proposalId}
                      className="rounded-lg border border-accent-warning/35 bg-accent-warning/10 p-2.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div dir="ltr" className="truncate font-mono text-[10px] font-semibold text-accent-warning">
                            {proposalId || "—"}
                          </div>
                          <div dir="ltr" className="mt-0.5 truncate font-mono text-[9px] text-muted-foreground">
                            {proposal.playbook_id || "playbook"} · v{proposal.base_version ?? 1}
                          </div>
                        </div>
                        <StatusBadge tone="amber">
                          <ShieldCheck className="h-3 w-3 shrink-0" aria-hidden="true" />
                          <span>{proposal.approval_policy || "AZK-R15"}</span>
                        </StatusBadge>
                      </div>
                      {proposal.failure_reason && (
                        <p className="mt-1.5 text-[10px] leading-relaxed text-foreground">
                          {proposal.failure_reason}
                        </p>
                      )}
                      {proposal.suggested_rule && (
                        <div dir="ltr" className="mt-1.5 rounded border border-border-subtle bg-surface p-1.5 font-mono text-[9px] text-muted-foreground">
                          <span className="font-semibold text-primary">{proposal.suggested_rule.rule_id || "rule"}</span>
                          {proposal.suggested_rule.check ? ` · ${proposal.suggested_rule.check}` : ""}
                          {proposal.suggested_rule.description ? ` — ${proposal.suggested_rule.description}` : ""}
                        </div>
                      )}
                      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                        <label className="flex items-center gap-1.5 text-[10px] text-foreground">
                          <input
                            type="checkbox"
                            checked={confirmed}
                            onChange={(event) =>
                              setPatchConfirmation((previous) => ({
                                ...previous,
                                [proposalId]: event.target.checked,
                              }))
                            }
                            className="h-3.5 w-3.5 rounded border border-border-strong bg-surface accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                          />
                          <span>
                            {isFa
                              ? "تأیید مالک را می‌پذیرم (AZK-R15)"
                              : "I confirm explicit owner approval (AZK-R15)"}
                          </span>
                        </label>
                        <ActionButton
                          type="button"
                          size="sm"
                          variant="primary"
                          onClick={() => void handleApprovePatch(proposalId)}
                          disabled={!confirmed || approving || !proposalId}
                          className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                        >
                          {approving ? (
                            <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                          ) : (
                            <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                          )}
                          <span>{isFa ? "تأیید وصله" : "Approve Patch"}</span>
                        </ActionButton>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

          <div className="rounded-lg border border-border-subtle bg-canvas p-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-medium text-foreground">
                <BookOpen className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span>{isFa ? "جعبه‌ابزار مستندات محلی Kiwix" : "Local Kiwix DevDocs Toolbox"}</span>
              </div>
              <span dir="ltr" className="font-mono text-[9px] text-muted-foreground">
                Python · FastAPI · PostgreSQL · Next.js · React
              </span>
            </div>
            <div className="flex flex-col gap-2 sm:flex-row">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute start-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <input
                  type="text"
                  value={kiwixQuery}
                  onChange={(event) => setKiwixQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") void handleKiwixSearch();
                  }}
                  aria-label={isFa ? "جستجو در مستندات آفلاین" : "Search offline DevDocs"}
                  placeholder={isFa ? "جستجو در مستندات آفلاین..." : "Search offline DevDocs..."}
                  className="h-8 w-full rounded-md border border-border-strong bg-surface ps-8 pe-3 text-[11px] text-foreground placeholder:text-muted-foreground focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                />
              </div>
              <input
                type="text"
                dir="ltr"
                value={kiwixBook}
                onChange={(event) => setKiwixBook(event.target.value)}
                aria-label={isFa ? "نام کتاب Kiwix (اختیاری)" : "Kiwix book filter (optional)"}
                placeholder={isFa ? "کتاب (اختیاری)" : "book (optional)"}
                className="h-8 w-full rounded-md border border-border-strong bg-surface px-2.5 font-mono text-[10px] text-foreground placeholder:text-muted-foreground focus-visible:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary sm:w-36"
              />
              <ActionButton
                type="button"
                size="sm"
                onClick={() => void handleKiwixSearch()}
                disabled={kiwixLoading || !kiwixQuery.trim()}
                className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                {kiwixLoading ? (
                  <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                ) : (
                  <Search className="h-3 w-3" aria-hidden="true" />
                )}
                <span>{isFa ? "جستجو" : "Search"}</span>
              </ActionButton>
            </div>
            {kiwixError && (
              <div
                role="alert"
                className="mt-2 flex items-start gap-2 rounded border border-accent-danger/40 bg-accent-danger/10 p-2 text-[10px] text-accent-danger"
              >
                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                <span>{kiwixError}</span>
              </div>
            )}
            {kiwixResult && (
              <div className="mt-2 space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[10px] text-muted-foreground">
                  <StatusBadge tone="emerald">
                    <BookOpen className="h-3 w-3 shrink-0" aria-hidden="true" />
                    <span>{isFa ? "آفلاین" : "OFFLINE"}</span>
                  </StatusBadge>
                  <span dir="ltr">
                    {kiwixResult.archives_searched ?? 0} archives ·{" "}
                    {Array.isArray(kiwixResult.matches) ? kiwixResult.matches.length : 0} matches
                  </span>
                </div>
                {Array.isArray(kiwixResult.matches) && kiwixResult.matches.length > 0 && (
                  <ul className="space-y-1">
                    {kiwixResult.matches.slice(0, 6).map((match, index) => (
                      <li
                        key={`${match.archive || "archive"}-${index}`}
                        className="rounded border border-border-subtle bg-surface px-2 py-1.5"
                      >
                        <div className="truncate text-[11px] text-foreground">
                          {match.title || "—"}
                        </div>
                        {match.archive && (
                          <div dir="ltr" className="truncate font-mono text-[9px] text-muted-foreground">
                            {match.archive}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                {kiwixResult.article_excerpt && (
                  <div className="rounded border border-border-subtle bg-surface p-2">
                    <div className="mb-1 text-[10px] font-medium text-primary">
                      {kiwixResult.article_title || (isFa ? "بریده مقاله" : "Article Excerpt")}
                    </div>
                    <p className="max-h-40 overflow-auto whitespace-pre-line text-[10px] leading-relaxed text-ink-secondary">
                      {kiwixResult.article_excerpt}
                    </p>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-canvas p-2.5">
            <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
              {fallback ? (
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-accent-warning" aria-hidden="true" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
              )}
              <span>
                {fallback
                  ? isFa
                    ? "کاتالوگ زنده در دسترس نیست؛ کتابچه‌های پایه نمایش داده می‌شوند."
                    : "Live catalog unavailable; curated base playbooks are shown."
                  : isFa
                    ? "قواعد از کاتالوگ زنده SKILL.md خوانده می‌شوند."
                    : "Rules are read from the live SKILL.md catalog."}
              </span>
            </div>
            <ActionButton
              type="button"
              size="sm"
              variant="ghost"
              disabled
              title="AZK-R15"
              className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <Lock className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{isFa ? "پیشنهاد وصله قاعده (نیازمند مالک)" : "Propose Rule Patch (Owner)"}</span>
            </ActionButton>
          </div>
        </div>
      </div>
    </div>
  );
}
