"""
AZARK OS — Proactive Scenario Observer (NVIDIA Coco + MineContext + ATLAS Reflex).
Strictly read-only Observer Agent separated from Action/PolicyGate:
  1. Captures real cross-platform OS/Desktop, Git, PolicyGate, OperatorTaskJournal & Qdrant signals.
  2. Maintains compact Coco-style working_state + implicit feedback loop (accept/dismiss).
  3. Generates multi-type grounded MineContext cards: `fix`, `watch`, `todo`, `resurface`.
  4. Scores via System-1 (idle/on-change) + ATLAS Reflex (TabPFN / calibrated sklearn on CSV).
  5. Enforces Online Silence Gate & adaptive poll interval (SleepCalculator).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

import httpx
from pydantic import BaseModel, Field

from core.operator.decision_engine import (
    AgentHarnessMiddleware,
    DecisionEngineError,
    get_default_harness_middleware,
)
from core.operator.os_context_adapter import OSContextAdapter, OSContextSnapshot
from core.tabular.reflex_ranker import (
    AtlasReflexRanker,
    ReflexCandidateFeatures,
    ReflexRankerStatus,
)

logger = logging.getLogger("AZARK.Operator.ProactiveObserver")


class ProactiveScenarioCard(BaseModel):
    id: str
    badge: str
    badge_tone: str = "neutral"  # cyan | lime | amber | rose | neutral
    card_type: str  # fix | watch | todo | resurface
    card_source: str  # git | system | memory_qdrant | tasks | security | kiwix | atlas | desktop
    route: str  # D0 | D1 | D2 | D3 | SEC
    title_fa: str
    title_en: str
    reason_fa: str
    reason_en: str
    prompt_fa: str
    prompt_en: str
    score: float
    system1_prob: Optional[float] = None
    atlas_prob: Optional[float] = None
    evidence: Dict[str, Any] = Field(default_factory=dict)
    features: ReflexCandidateFeatures


class ProactiveCycleResponse(BaseModel):
    generated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    state_hash: str
    cycle_index: int
    recommended_poll_seconds: int
    silence_gate_active: bool = False
    working_state_fa: str
    working_state_en: str
    platform_id: str
    os_name: str
    window_capture: str
    active_window_title: Optional[str] = None
    active_app_groups: List[str] = Field(default_factory=list)
    total_candidates: int
    atlas_reflex: ReflexRankerStatus
    scenarios: List[ProactiveScenarioCard] = Field(default_factory=list)


class ScenarioFeedbackRequest(BaseModel):
    scenario_id: str
    accepted: bool
    card_source: str = "system"
    card_type: str = "todo"
    route_tier: str = "D1"
    platform: Optional[str] = None
    active_app_group: str = "other"
    system1_prob: float = 0.5
    features: Optional[ReflexCandidateFeatures] = None


class ProactiveObserverEngine:
    """
    Read-only Observer Agent that continuously surfaces fresh, grounded, rotating scenarios.
    Never invents fake telemetry and never grants tool execution authority.
    """

    def __init__(
        self,
        *,
        os_adapter: Optional[OSContextAdapter] = None,
        reflex_ranker: Optional[AtlasReflexRanker] = None,
        harness_middleware: Optional[AgentHarnessMiddleware] = None,
        qdrant_url: Optional[str] = None,
        dismiss_cooldown_seconds: float = 300.0,
    ) -> None:
        self.os_adapter = os_adapter or OSContextAdapter()
        self.reflex_ranker = reflex_ranker or AtlasReflexRanker()
        self.harness_middleware = harness_middleware or get_default_harness_middleware()
        self.qdrant_url = (
            qdrant_url or os.getenv("AZARK_QDRANT_URL") or "http://127.0.0.1:16333"
        ).rstrip("/")
        self.dismiss_cooldown_seconds = float(dismiss_cooldown_seconds)
        self._dismissed_until: Dict[str, float] = {}
        self._last_shown_at: Dict[str, float] = {}
        self._cycle_counter: int = 0
        self._cached_sys1_scores: Dict[str, Dict[str, float]] = {}
        self._last_candidate_features: Dict[str, ReflexCandidateFeatures] = {}

    async def _probe_qdrant_collections(self) -> List[Dict[str, Any]]:
        """Lightweight read-only REST probe to Qdrant (:16333); gracefully skips if offline."""
        try:
            async with httpx.AsyncClient(timeout=0.7) as client:
                resp = await client.get(f"{self.qdrant_url}/collections")
                if resp.status_code != 200:
                    return []
                cols = (resp.json().get("result") or {}).get("collections") or []
                out: List[Dict[str, Any]] = []
                for c in cols[:4]:
                    cname = str(c.get("name") or "").strip()
                    if not cname:
                        continue
                    pts = None
                    try:
                        det = await client.get(f"{self.qdrant_url}/collections/{cname}")
                        if det.status_code == 200:
                            pts = (det.json().get("result") or {}).get("points_count")
                    except Exception:
                        pass
                    out.append({"name": cname, "points_count": pts})
                return out
        except Exception:
            return []

    async def _collect_runtime_signals(
        self,
        *,
        policy_gate: Optional[Any] = None,
        journal: Optional[Any] = None,
    ) -> Dict[str, Any]:
        pending_approvals: List[Any] = []
        recent_tasks: List[Any] = []

        if policy_gate is not None and hasattr(policy_gate, "store"):
            try:
                if hasattr(policy_gate.store, "list_pending"):
                    pending_approvals = await policy_gate.store.list_pending()
            except Exception as exc:
                logger.debug("PolicyGate pending read skipped: %s", exc)

        if journal is not None and hasattr(journal, "list_recent"):
            try:
                recent_tasks = await journal.list_recent(limit=8)
            except Exception as exc:
                logger.debug("OperatorTaskJournal read skipped: %s", exc)

        qdrant_cols = await self._probe_qdrant_collections()
        s1_snap = (
            self.harness_middleware.engine.telemetry_snapshot()
            if self.harness_middleware is not None
            else {}
        )
        return {
            "pending_approvals": pending_approvals,
            "recent_tasks": recent_tasks,
            "qdrant_collections": qdrant_cols,
            "system_one": s1_snap,
        }

    def _build_working_state(
        self,
        os_ctx: OSContextSnapshot,
        signals: Dict[str, Any],
    ) -> tuple[str, str]:
        fa_parts: List[str] = []
        en_parts: List[str] = []

        if os_ctx.git_branch:
            if os_ctx.git_dirty_count > 0:
                fa_parts.append(f"شاخه {os_ctx.git_branch} ({os_ctx.git_dirty_count} فایل تغییریافته)")
                en_parts.append(f"branch {os_ctx.git_branch} ({os_ctx.git_dirty_count} dirty files)")
            else:
                fa_parts.append(f"شاخه {os_ctx.git_branch} (پاک)")
                en_parts.append(f"branch {os_ctx.git_branch} (clean)")

        if os_ctx.active_window_title:
            fa_parts.append(f"پنجره فعال: {os_ctx.active_window_title[:40]}")
            en_parts.append(f"window: {os_ctx.active_window_title[:40]}")
        elif os_ctx.active_app_groups:
            apps = "، ".join(os_ctx.active_app_groups[:3])
            fa_parts.append(f"محیط فعال: {apps}")
            en_parts.append(f"active apps: {', '.join(os_ctx.active_app_groups[:3])}")

        fa_parts.append(f"RAM {os_ctx.ram_pct:.0f}% · CPU {os_ctx.cpu_pct:.0f}%")
        en_parts.append(f"RAM {os_ctx.ram_pct:.0f}% · CPU {os_ctx.cpu_pct:.0f}%")

        pending_cnt = len(signals.get("pending_approvals") or [])
        if pending_cnt:
            fa_parts.append(f"{pending_cnt} تأییدیه منتظر")
            en_parts.append(f"{pending_cnt} pending approval(s)")

        return " | ".join(fa_parts), " | ".join(en_parts)

    def _novelty_hours(self, scenario_id: str, now_ts: float) -> float:
        last = self._last_shown_at.get(scenario_id)
        if last is None:
            return 24.0
        return round(max(0.0, (now_ts - last) / 3600.0), 3)

    def _generate_candidates(
        self,
        os_ctx: OSContextSnapshot,
        signals: Dict[str, Any],
        now_dt: datetime,
        now_ts: float,
    ) -> List[tuple[ProactiveScenarioCard, float]]:
        pending_approvals = signals.get("pending_approvals") or []
        recent_tasks = signals.get("recent_tasks") or []
        qdrant_cols = signals.get("qdrant_collections") or []
        s1_snap = signals.get("system_one") or {}

        failed_tasks = [t for t in recent_tasks if str(getattr(t, "state", "")).endswith("FAILED")]
        paused_tasks = [t for t in recent_tasks if str(getattr(t, "state", "")).endswith("PAUSED_FOR_APPROVAL")]

        def _make_card(
            *,
            cid: str,
            badge: str,
            tone: str,
            ctype: str,
            source: str,
            route: str,
            title_fa: str,
            title_en: str,
            reason_fa: str,
            reason_en: str,
            prompt_fa: str,
            prompt_en: str,
            base_priority: float,
            evidence: Dict[str, Any],
        ) -> tuple[ProactiveScenarioCard, float]:
            feats = ReflexCandidateFeatures(
                scenario_id=cid,
                card_source=source,
                card_type=ctype,
                route_tier=route,
                platform=os_ctx.platform_id,
                active_app_group=os_ctx.primary_app_group,
                hour_of_day=now_dt.hour,
                day_of_week=now_dt.weekday(),
                cpu_pct=os_ctx.cpu_pct,
                ram_pct=os_ctx.ram_pct,
                git_dirty_count=os_ctx.git_dirty_count,
                pending_approvals=len(pending_approvals),
                recent_task_failures=len(failed_tasks),
                system1_prob=base_priority,
                novelty_hours=self._novelty_hours(cid, now_ts),
                dismiss_streak=self.reflex_ranker.recent_dismiss_streak(source),
            )
            card = ProactiveScenarioCard(
                id=cid,
                badge=badge,
                badge_tone=tone,
                card_type=ctype,
                card_source=source,
                route=route,
                title_fa=title_fa,
                title_en=title_en,
                reason_fa=reason_fa,
                reason_en=reason_en,
                prompt_fa=prompt_fa,
                prompt_en=prompt_en,
                score=round(base_priority, 4),
                evidence=evidence,
                features=feats,
            )
            return card, base_priority

        pool: List[tuple[ProactiveScenarioCard, float]] = []

        # 1) PolicyGate pending approvals (highest urgency watch)
        if pending_approvals:
            first_tool = getattr(pending_approvals[0], "tool_name", "action")
            pool.append(
                _make_card(
                    cid=f"sec-pending-{len(pending_approvals)}",
                    badge="SEC · PolicyGate",
                    tone="rose",
                    ctype="watch",
                    source="security",
                    route="SEC",
                    title_fa=f"بررسی {len(pending_approvals)} تأییدیه منتظر ({first_tool})",
                    title_en=f"Review {len(pending_approvals)} pending approval(s) ({first_tool})",
                    reason_fa="درخواست در صف PolicyGate منتظر تصمیم انسانی است.",
                    reason_en="Action queued in PolicyGate awaiting human decision.",
                    prompt_fa=f"لیست درخواست‌های منتظر تأیید در PolicyGate به‌ویژه ابزار {first_tool} را تحلیل ریسک کن",
                    prompt_en=f"Audit pending PolicyGate approval requests, especially tool {first_tool}",
                    base_priority=0.95,
                    evidence={"pending_count": len(pending_approvals), "tool": first_tool},
                )
            )

        # 2) Paused or failed Operator tasks
        if paused_tasks:
            pt = paused_tasks[0]
            tid = str(getattr(pt, "task_id", "task"))
            pool.append(
                _make_card(
                    cid=f"task-paused-{tid[:8]}",
                    badge="TASK · TODO",
                    tone="amber",
                    ctype="todo",
                    source="tasks",
                    route="D1",
                    title_fa=f"ادامه تسک متوقف‌شده ({tid[:10]})",
                    title_en=f"Resume paused task ({tid[:10]})",
                    reason_fa=f"تسک در وضعیت انتظار تأیید است: {str(getattr(pt, 'instruction', ''))[:60]}",
                    reason_en=f"Task paused awaiting approval: {str(getattr(pt, 'instruction', ''))[:60]}",
                    prompt_fa=f"وضعیت و گام متوقف‌شده تسک {tid} را خلاصه کن و بگو چه مجوزی لازم دارد",
                    prompt_en=f"Summarize paused task {tid} and explain what approval is required",
                    base_priority=0.90,
                    evidence={"task_id": tid},
                )
            )

        if failed_tasks:
            ft = failed_tasks[0]
            tid = str(getattr(ft, "task_id", "task"))
            err = str(getattr(ft, "error_message", "") or "execution failure")[:70]
            pool.append(
                _make_card(
                    cid=f"task-fix-{tid[:8]}",
                    badge="TASK · FIX",
                    tone="rose",
                    ctype="fix",
                    source="tasks",
                    route="D2",
                    title_fa=f"عیب‌یابی تسک ناموفق ({tid[:10]})",
                    title_en=f"Diagnose failed task ({tid[:10]})",
                    reason_fa=f"خطای ثبت‌شده: {err}",
                    reason_en=f"Recorded error: {err}",
                    prompt_fa=f"علت ریشه‌ای شکست تسک {tid} را بررسی کن و راه‌حل دقیق بده",
                    prompt_en=f"Perform root-cause diagnosis for failed task {tid} and propose a fix",
                    base_priority=0.88,
                    evidence={"task_id": tid, "error": err},
                )
            )

        # 3) Live Git workspace signals (Backend / Frontend / Commit prep)
        if os_ctx.git_backend_dirty:
            sample = Path(os_ctx.git_backend_dirty[0]).name
            pool.append(
                _make_card(
                    cid="git-fix-backend",
                    badge="GIT · FIX",
                    tone="cyan",
                    ctype="fix",
                    source="git",
                    route="D1",
                    title_fa=f"ممیزی {len(os_ctx.git_backend_dirty)} فایل تغییریافته بک‌اند ({sample})",
                    title_en=f"Audit {len(os_ctx.git_backend_dirty)} modified backend file(s) ({sample})",
                    reason_fa=f"فایل‌های تغییریافته در backend/ روی شاخه {os_ctx.git_branch or 'main'}",
                    reason_en=f"Uncommitted changes under backend/ on {os_ctx.git_branch or 'main'}",
                    prompt_fa=f"وضعیت git مخزن را بررسی کن و فایل {os_ctx.git_backend_dirty[0]} را برای خطا یا تست لازم چک کن",
                    prompt_en=f"Inspect git status and review {os_ctx.git_backend_dirty[0]} for regressions or needed pytest checks",
                    base_priority=0.87,
                    evidence={"files": os_ctx.git_backend_dirty[:4]},
                )
            )

        if os_ctx.git_frontend_dirty:
            sample = Path(os_ctx.git_frontend_dirty[0]).name
            pool.append(
                _make_card(
                    cid="git-fix-frontend",
                    badge="UI · FIX",
                    tone="cyan",
                    ctype="fix",
                    source="git",
                    route="D1",
                    title_fa=f"بررسی {len(os_ctx.git_frontend_dirty)} تغییر فرانت‌اند ({sample})",
                    title_en=f"Review {len(os_ctx.git_frontend_dirty)} frontend change(s) ({sample})",
                    reason_fa="تغییرات کامیت‌نشده در رابط Next.js/Tailwind شناسایی شد.",
                    reason_en="Uncommitted edits detected in Next.js/Tailwind frontend.",
                    prompt_fa=f"تغییرات فایل {os_ctx.git_frontend_dirty[0]} را بررسی کن و مطمئن شو خطای TypeScript یا RTL ندارد",
                    prompt_en=f"Review changes in {os_ctx.git_frontend_dirty[0]} for TypeScript or RTL layout issues",
                    base_priority=0.84,
                    evidence={"files": os_ctx.git_frontend_dirty[:4]},
                )
            )

        if os_ctx.git_dirty_count > 0:
            pool.append(
                _make_card(
                    cid="git-todo-commit",
                    badge="GIT · TODO",
                    tone="lime",
                    ctype="todo",
                    source="git",
                    route="D0",
                    title_fa=f"گزارش وضعیت Git ({os_ctx.git_dirty_count} تغییر آماده بررسی)",
                    title_en=f"Git status digest ({os_ctx.git_dirty_count} pending changes)",
                    reason_fa=f"شاخه فعال: {os_ctx.git_branch or 'unknown'}",
                    reason_en=f"Active branch: {os_ctx.git_branch or 'unknown'}",
                    prompt_fa="وضعیت دقیق git status مخزن AZARK را نشان بده و فایل‌های تغییریافته را دسته‌بندی کن",
                    prompt_en="Inspect git status of AZARK repository and group modified files cleanly",
                    base_priority=0.78,
                    evidence={"dirty_count": os_ctx.git_dirty_count, "branch": os_ctx.git_branch},
                )
            )
        else:
            pool.append(
                _make_card(
                    cid="git-clean-check",
                    badge="GIT · D0",
                    tone="neutral",
                    ctype="todo",
                    source="git",
                    route="D0",
                    title_fa="بررسی سلامت مخزن و ساختار فایل‌های پروژه",
                    title_en="Inspect repository health & workspace layout",
                    reason_fa=f"مخزن روی شاخه {os_ctx.git_branch or 'main'} تمیز است.",
                    reason_en=f"Repository on {os_ctx.git_branch or 'main'} is clean.",
                    prompt_fa="وضعیت git مخزن و لیست فایل‌های کلیدی پروژه را نمایش بده",
                    prompt_en="Check git status and list key project workspace files",
                    base_priority=0.58,
                    evidence={"branch": os_ctx.git_branch},
                )
            )

        # 4) Desktop / Windows active context
        if os_ctx.active_window_title:
            pool.append(
                _make_card(
                    cid="desktop-win-active",
                    badge="DESKTOP · CTX",
                    tone="cyan",
                    ctype="resurface",
                    source="desktop",
                    route="D1",
                    title_fa=f"کانتکست پنجره فعال: {os_ctx.active_window_title[:28]}",
                    title_en=f"Active window context: {os_ctx.active_window_title[:28]}",
                    reason_fa=f"اپلیکیشن فعال روی {os_ctx.os_name}: {os_ctx.active_process_name or os_ctx.primary_app_group}",
                    reason_en=f"Foreground app on {os_ctx.os_name}: {os_ctx.active_process_name or os_ctx.primary_app_group}",
                    prompt_fa=f"بر اساس کار فعلی من در «{os_ctx.active_window_title[:60]}» و حافظه پروژه، چه مستندات یا کارهای مرتبطی داریم؟",
                    prompt_en=f"Based on my active window '{os_ctx.active_window_title[:60]}' and project memory, what relevant docs or next steps exist?",
                    base_priority=0.83,
                    evidence={"window": os_ctx.active_window_title, "process": os_ctx.active_process_name},
                )
            )
        elif "mt5_trading" in os_ctx.active_app_groups:
            pool.append(
                _make_card(
                    cid="desktop-mt5-atlas",
                    badge="QUANT · ATLAS",
                    tone="lime",
                    ctype="resurface",
                    source="atlas",
                    route="D2",
                    title_fa="تحلیل CSV بک‌تست و فیلتر Meta-Labeling در ATLAS",
                    title_en="Analyze backtest CSV & Meta-Labeling in ATLAS",
                    reason_fa="ابزار تریدینگ فعال روی دسکتاپ شناسایی شد.",
                    reason_en="Trading application detected active on desktop.",
                    prompt_fa="دیتاست‌های آماده در ATLAS را بررسی کن و بگو چطور روی خروجی استراتژی XAUUSD فیلتر Meta-Labeling ببندیم",
                    prompt_en="Check available ATLAS datasets and outline a Meta-Labeling workflow for XAUUSD strategy logs",
                    base_priority=0.82,
                    evidence={"app_groups": os_ctx.active_app_groups},
                )
            )
        elif "ide" in os_ctx.active_app_groups:
            pool.append(
                _make_card(
                    cid="desktop-ide-graph",
                    badge="IDE · CODE",
                    tone="cyan",
                    ctype="todo",
                    source="desktop",
                    route="D1",
                    title_fa="بازبینی معماری ماژول‌های هسته در حین کدنویسی",
                    title_en="Inspect core module architecture while coding",
                    reason_fa=f"محیط کدنویسی فعال روی {os_ctx.os_name} شناسایی شد.",
                    reason_en=f"Active IDE detected on {os_ctx.os_name}.",
                    prompt_fa="ساختار پوشه core/operator و ارتباط RoadMapOperator با PolicyGate را خلاصه کن",
                    prompt_en="Summarize core/operator structure and how RoadMapOperator integrates with PolicyGate",
                    base_priority=0.68,
                    evidence={"app_groups": os_ctx.active_app_groups},
                )
            )

        # 5) System telemetry & local services health
        if os_ctx.ram_pct >= 75.0 or os_ctx.cpu_pct >= 70.0:
            pool.append(
                _make_card(
                    cid="sys-resource-watch",
                    badge="SYS · WATCH",
                    tone="amber",
                    ctype="watch",
                    source="system",
                    route="D0",
                    title_fa=f"پایش فشار منابع (RAM {os_ctx.ram_pct:.0f}% · CPU {os_ctx.cpu_pct:.0f}%)",
                    title_en=f"Inspect resource pressure (RAM {os_ctx.ram_pct:.0f}% · CPU {os_ctx.cpu_pct:.0f}%)",
                    reason_fa="مصرف لحظه‌ای حافظه یا پردازنده از آستانه ۷۵٪ عبور کرده است.",
                    reason_en="Live memory or CPU usage exceeded threshold.",
                    prompt_fa=f"مصرف RAM روی {os_ctx.ram_pct:.0f}% و CPU روی {os_ctx.cpu_pct:.0f}% است؛ وضعیت سرویس‌های هسته و مدل‌های فعال را گزارش بده",
                    prompt_en=f"RAM is at {os_ctx.ram_pct:.0f}% and CPU at {os_ctx.cpu_pct:.0f}%; audit active core services and loaded models",
                    base_priority=0.85,
                    evidence={"ram_pct": os_ctx.ram_pct, "cpu_pct": os_ctx.cpu_pct},
                )
            )

        missing_core = [p for p in (11434, 15432, 16333, 17687) if p not in os_ctx.active_local_ports]
        if missing_core:
            pool.append(
                _make_card(
                    cid="sys-ports-watch",
                    badge="OPS · WATCH",
                    tone="rose",
                    ctype="watch",
                    source="system",
                    route="D0",
                    title_fa=f"بررسی پورت‌های غیرفعال هسته ({', '.join(str(p) for p in missing_core)})",
                    title_en=f"Check inactive core ports ({', '.join(str(p) for p in missing_core)})",
                    reason_fa="یک یا چند سرویس زیرساخت محلی پاسخ نمی‌دهد.",
                    reason_en="One or more local infrastructure ports did not respond.",
                    prompt_fa=f"پورت‌های {missing_core} پاسخ نمی‌دهند؛ وضعیت سرویس‌های Postgres، Qdrant، Neo4j و Ollama را بررسی کن",
                    prompt_en=f"Ports {missing_core} are unreachable; check Postgres, Qdrant, Neo4j, and Ollama health",
                    base_priority=0.86,
                    evidence={"missing_ports": missing_core},
                )
            )
        else:
            pool.append(
                _make_card(
                    cid="sys-kernel-health",
                    badge="D0 · Zero-LLM",
                    tone="cyan",
                    ctype="watch",
                    source="system",
                    route="D0",
                    title_fa=f"سلامت هسته و سرویس‌ها (۶/۶ پورت · RAM {os_ctx.ram_pct:.0f}%)",
                    title_en=f"Kernel & services check (6/6 ports · RAM {os_ctx.ram_pct:.0f}%)",
                    reason_fa="همه سرویس‌های محلی (8000/3000/11434/15432/16333/17687) آنلاین‌اند.",
                    reason_en="All core local services are online.",
                    prompt_fa="status --kernel-inodes --verify-eventbus-singleton",
                    prompt_en="status --kernel-inodes --verify-eventbus-singleton",
                    base_priority=0.64,
                    evidence={"active_ports": os_ctx.active_local_ports, "ram_pct": os_ctx.ram_pct},
                )
            )

        # 6) Live Qdrant Tri-Hybrid Memory resurface cards (read-only REST)
        for col in qdrant_cols[:4]:
            cname = col["name"]
            pts = col.get("points_count")
            if isinstance(pts, int) and pts <= 0:
                continue
            pts_label_fa = f"{pts} بردار" if isinstance(pts, int) else "زنده"
            pts_label_en = f"{pts} vectors" if isinstance(pts, int) else "live"
            pool.append(
                _make_card(
                    cid=f"mem-qdrant-{cname}",
                    badge="MEM · RESURFACE",
                    tone="cyan",
                    ctype="resurface",
                    source="memory_qdrant",
                    route="D2",
                    title_fa=f"بازخوانی حافظه «{cname}» ({pts_label_fa})",
                    title_en=f"Resurface memory '{cname}' ({pts_label_en})",
                    reason_fa=f"کلکسیون فعال روی Qdrant (:16333) آماده بازیابی مستند است.",
                    reason_en="Active Qdrant (:16333) collection ready for grounded lookup.",
                    prompt_fa=f"مهم‌ترین تصمیم‌های معماری و قوانین PolicyGate ثبت‌شده در حافظه پروژه ({cname}) را خلاصه کن",
                    prompt_en=f"Summarize key architectural invariants and PolicyGate rules stored in project memory ({cname})",
                    base_priority=0.73,
                    evidence={"collection": cname, "points_count": pts},
                )
            )

        # 7) Context-matched Kiwix Offline Reference
        if os_ctx.git_frontend_dirty:
            k_lib, k_sym = "Next.js / React", "App Router hydration"
        elif os_ctx.git_backend_dirty:
            k_lib, k_sym = "FastAPI", "APIRouter"
        else:
            k_lib, k_sym = "Python / FastAPI", "asyncio TaskGroup"
        pool.append(
            _make_card(
                cid=f"kiwix-{k_sym.lower().replace(' ', '-')}",
                badge="KIWIX · OFFLINE",
                tone="lime",
                ctype="resurface",
                source="kiwix",
                route="D1",
                title_fa=f"مرجع آفلاین {k_lib}: {k_sym}",
                title_en=f"Offline {k_lib} docs: {k_sym}",
                reason_fa="پیشنهاد مرجع آفلاین متناسب با فایل‌های فعال فعلی.",
                reason_en="Offline archive lookup matched to current active workspace.",
                prompt_fa=f"در مستندات آفلاین Kiwix درباره {k_sym} در {k_lib} جستجو کن و نکات کاربردی را بیاور",
                prompt_en=f"Search offline Kiwix archives for {k_sym} in {k_lib} and summarize practical patterns",
                base_priority=0.66,
                evidence={"library": k_lib, "symbol": k_sym},
            )
        )

        # 8) System-1 Security Guard / ATLAS Reflex Telemetry card
        inj_blocked = int(s1_snap.get("injections_blocked") or 0)
        if inj_blocked > 0:
            pool.append(
                _make_card(
                    cid="sec-sys1-blocks",
                    badge="SYS1 · GUARD",
                    tone="rose",
                    ctype="watch",
                    source="security",
                    route="SEC",
                    title_fa=f"گزارش {inj_blocked} حمله Prompt Injection مسدودشده",
                    title_en=f"Audit {inj_blocked} blocked Prompt Injection(s)",
                    reason_fa="گاردریل System-1 اخیراً تلاش تزریق پرامپت را متوقف کرده است.",
                    reason_en="System-1 guard recently blocked prompt-injection attempts.",
                    prompt_fa="آخرین رخدادهای مسدودشده توسط گاردریل System-1 و وضعیت PolicyGate را گزارش بده",
                    prompt_en="Report recent System-1 prompt-injection blocks and current PolicyGate posture",
                    base_priority=0.89,
                    evidence={"injections_blocked": inj_blocked},
                )
            )
        else:
            pool.append(
                _make_card(
                    cid="sec-policy-probe",
                    badge="SEC · PolicyGate",
                    tone="rose",
                    ctype="watch",
                    source="security",
                    route="SEC",
                    title_fa="تست مرز امنیتی PolicyGate و گاردریل System-1",
                    title_en="Verify PolicyGate & System-1 security boundary",
                    reason_fa="اطمینان از عملکرد Fail-Closed روی دستورهای پرخطر.",
                    reason_en="Verify fail-closed enforcement on high-risk commands.",
                    prompt_fa="terminal_exec sysctl -w vm.swappiness=10",
                    prompt_en="terminal_exec sysctl -w vm.swappiness=10",
                    base_priority=0.55,
                    evidence={"guard_model": s1_snap.get("model", "qwen3:1.7b")},
                )
            )

        # 9) ATLAS Reflex self-inspection card
        pool.append(
            _make_card(
                cid="atlas-reflex-audit",
                badge="ATLAS · REFLEX",
                tone="amber",
                ctype="todo",
                source="atlas",
                route="D2",
                title_fa="تحلیل الگوی شخصی‌سازی در موتور جدولی ATLAS",
                title_en="Inspect personalization dataset in ATLAS",
                reason_fa="بررسی دیتاست CSV تعاملات و آمادگی مدل TabPFN/AutoGluon.",
                reason_en="Inspect behavioral CSV dataset and ATLAS tabular readiness.",
                prompt_fa="وضعیت سرویس ATLAS و دیتاست‌های CSV موجود را بررسی کن و بگو چطور دقت شخصی‌سازی را بالا ببریم",
                prompt_en="Inspect ATLAS status and available CSV datasets, and suggest improvements to personalization accuracy",
                base_priority=0.61,
                evidence={"dataset_path": str(self.reflex_ranker.csv_path)},
            )
        )

        return pool

    async def _maybe_score_with_system_one(
        self,
        os_ctx: OSContextSnapshot,
        working_state_en: str,
        pool: List[tuple[ProactiveScenarioCard, float]],
    ) -> Dict[str, float]:
        cached = self._cached_sys1_scores.get(os_ctx.state_hash)
        if cached is not None:
            return cached

        scores: Dict[str, float] = {}
        # Limit System-1 probes to top 4 candidates on state change to keep GPU & latency light
        top_candidates = sorted(pool, key=lambda pair: pair[1], reverse=True)[:4]
        for card, _ in top_candidates:
            try:
                sc = await self.harness_middleware.engine.score(
                    state=f"Working State: {working_state_en}\nCandidate Action: {card.title_en} — {card.reason_en}",
                    question="How immediately useful is suggesting this action right now?",
                    scale=("low", "medium", "high"),
                )
                scores[card.id] = sc.normalized_score
            except DecisionEngineError:
                break
        if scores:
            self._cached_sys1_scores = {os_ctx.state_hash: scores}
        return scores

    async def get_next_cycle(
        self,
        *,
        limit: int = 4,
        exclude_ids: Optional[Sequence[str]] = None,
        use_system_one: bool = False,
        policy_gate: Optional[Any] = None,
        journal: Optional[Any] = None,
    ) -> ProactiveCycleResponse:
        now_dt = datetime.now(timezone.utc)
        now_ts = time.time()
        self._cycle_counter += 1

        os_ctx = await asyncio.to_thread(self.os_adapter.capture)
        signals = await self._collect_runtime_signals(policy_gate=policy_gate, journal=journal)
        working_fa, working_en = self._build_working_state(os_ctx, signals)

        pool = self._generate_candidates(os_ctx, signals, now_dt, now_ts)

        # Clean expired dismiss cooldowns
        self._dismissed_until = {k: v for k, v in self._dismissed_until.items() if v > now_ts}

        # Optional System-1 semantic scoring on state change
        sys1_scores = (
            await self._maybe_score_with_system_one(os_ctx, working_en, pool)
            if use_system_one
            else self._cached_sys1_scores.get(os_ctx.state_hash, {})
        )

        # Update features with System-1 scores & run ATLAS Reflex prediction
        feature_list: List[ReflexCandidateFeatures] = []
        for card, base_p in pool:
            if card.id in sys1_scores:
                card.system1_prob = round(sys1_scores[card.id], 4)
                card.features.system1_prob = card.system1_prob
            feature_list.append(card.features)
            self._last_candidate_features[card.id] = card.features

        atlas_probs, reflex_status = await asyncio.to_thread(
            self.reflex_ranker.predict_acceptance_probs,
            feature_list,
        )

        excluded: Set[str] = {s.strip() for s in (exclude_ids or []) if s and s.strip()}
        ranked_active: List[ProactiveScenarioCard] = []
        ranked_fallback: List[ProactiveScenarioCard] = []

        for card, base_p in pool:
            if card.id in self._dismissed_until:
                continue

            ap = atlas_probs.get(card.id)
            card.atlas_prob = ap
            s1_val = (
                (0.5 * base_p) + (0.5 * card.system1_prob)
                if card.system1_prob is not None
                else base_p
            )
            prior = self.reflex_ranker.source_acceptance_prior(card.card_source)
            rep_penalty = 0.25 if card.id in excluded else 0.0
            streak_penalty = min(0.25, 0.08 * card.features.dismiss_streak)

            if ap is not None:
                final_score = (0.55 * ap) + (0.45 * s1_val) - rep_penalty - streak_penalty
            else:
                final_score = (0.75 * s1_val) + (0.25 * prior) - rep_penalty - streak_penalty

            card.score = round(max(0.0, min(1.0, final_score)), 4)
            if card.id in excluded:
                ranked_fallback.append(card)
            else:
                ranked_active.append(card)

        ranked_active.sort(key=lambda c: c.score, reverse=True)
        ranked_fallback.sort(key=lambda c: c.score, reverse=True)

        selected = ranked_active[: max(1, limit)]
        if len(selected) < limit:
            selected.extend(ranked_fallback[: max(0, limit - len(selected))])

        # Online Silence Gate + SleepCalculator adaptive poll interval
        global_dismiss_streak = self.reflex_ranker.recent_dismiss_streak()
        top_score = selected[0].score if selected else 0.0
        silence_gate = (not selected) or (global_dismiss_streak >= 4 and top_score < 0.45)

        if silence_gate:
            poll_seconds = 60
        elif os_ctx.git_dirty_count > 0 or signals.get("pending_approvals"):
            poll_seconds = 25
        else:
            poll_seconds = 35

        for c in selected:
            self._last_shown_at[c.id] = now_ts

        return ProactiveCycleResponse(
            state_hash=os_ctx.state_hash,
            cycle_index=self._cycle_counter,
            recommended_poll_seconds=poll_seconds,
            silence_gate_active=silence_gate,
            working_state_fa=working_fa,
            working_state_en=working_en,
            platform_id=os_ctx.platform_id,
            os_name=os_ctx.os_name,
            window_capture=os_ctx.window_capture,
            active_window_title=os_ctx.active_window_title,
            active_app_groups=os_ctx.active_app_groups,
            total_candidates=len(pool),
            atlas_reflex=reflex_status,
            scenarios=[] if silence_gate else selected,
        )

    def record_feedback(self, req: ScenarioFeedbackRequest) -> Dict[str, Any]:
        """Records implicit user accept/dismiss signal into ATLAS Reflex CSV & updates cooldowns."""
        feats = req.features or self._last_candidate_features.get(req.scenario_id)
        if feats is None:
            now_dt = datetime.now(timezone.utc)
            os_ctx = self.os_adapter.capture()
            feats = ReflexCandidateFeatures(
                scenario_id=req.scenario_id,
                card_source=req.card_source,
                card_type=req.card_type,
                route_tier=req.route_tier,
                platform=req.platform or os_ctx.platform_id,
                active_app_group=req.active_app_group or os_ctx.primary_app_group,
                hour_of_day=now_dt.hour,
                day_of_week=now_dt.weekday(),
                cpu_pct=os_ctx.cpu_pct,
                ram_pct=os_ctx.ram_pct,
                git_dirty_count=os_ctx.git_dirty_count,
                system1_prob=req.system1_prob,
            )

        total_rows = self.reflex_ranker.record_feedback(feats, accepted=req.accepted)
        if not req.accepted:
            self._dismissed_until[req.scenario_id] = time.time() + self.dismiss_cooldown_seconds
        else:
            self._dismissed_until.pop(req.scenario_id, None)

        _, status = self.reflex_ranker.predict_acceptance_probs([])
        return {
            "recorded": True,
            "scenario_id": req.scenario_id,
            "accepted": req.accepted,
            "labeled_rows": total_rows,
            "atlas_reflex": status.model_dump(),
        }


_DEFAULT_OBSERVER: Optional[ProactiveObserverEngine] = None


def get_default_proactive_observer() -> ProactiveObserverEngine:
    global _DEFAULT_OBSERVER
    if _DEFAULT_OBSERVER is None:
        _DEFAULT_OBSERVER = ProactiveObserverEngine()
    return _DEFAULT_OBSERVER
