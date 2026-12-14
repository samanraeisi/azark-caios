"""
AZARK OS — Unified Context Resolver (Roadmap Section 4.1 & Phase 6).
Provides progressive context loading (L0 / L1 / L2) with strict Provenance tracking across:
1. Personal & Architectural Vector Knowledge (Qdrant / ControlledMemoryPromoter)
2. Offline Reference Vault (Kiwix ZIMs)
3. Local Repository Code Intelligence (AST symbol & path discovery)
4. Structural Graph & Nomad Knowledge Nodes (Neo4j / Nomad)
Filters stale/rolled-back facts, resolves conflicting memories deterministically,
and treats all retrieved content as untrusted data without execution authority.
"""

from __future__ import annotations

import asyncio
import logging
import re

_CAMEL_SYM_RE = re.compile(r"\b[A-Z][a-zA-Z0-9]{2,}\b")
_SNAKE_SYM_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_QUERY_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{3,}|[\u0600-\u06FF]{2,}")
_GRAPH_SEED_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{2,}")
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core.llm.translation_normalizer import normalize_instruction_to_english
from core.memory.graph_sync import GraphMemorySync
from core.memory.local_kb import LocalKnowledgeBase
from core.memory.promoter import ControlledMemoryPromoter
from core.operator.decision_engine import (
    AgentHarnessMiddleware,
    DecisionEngineError,
    get_default_harness_middleware,
)
from core.tools.bounded_diagnostic_tools import KiwixSearchTool
from nexus.infrastructure.adapters.local_code_intelligence import LocalCodeIntelligenceAdapter

logger = logging.getLogger("AZARK.Memory.ContextResolver")


class ContextDepth(str, Enum):
    """Progressive context loading tiers to protect bounded context windows."""

    L0 = "L0"  # Compact metadata & provenance pointers only (~150 tokens)
    L1 = "L1"  # Distilled excerpts + top code symbols (~650 tokens; default for 3B Lite)
    L2 = "L2"  # Full excerpts + expanded multi-source context (~1800 tokens; for 27B Boost)


class ContextProvenanceItem(BaseModel):
    """Auditable provenance record for every context fragment injected into reasoning."""

    source_tier: str  # qdrant_personal | promoted_memory | kiwix_offline | code_ast | neo4j_graph | nomad_knowledge
    source_id: str
    title: str
    score: float = 0.0
    confidence: float = 0.85
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    sensitivity: str = "internal"
    is_stale: bool = False
    conflict_note: Optional[str] = None
    excerpt: str = ""


class ResolvedContextPackage(BaseModel):
    """Structured context envelope returned by UnifiedContextResolver."""

    query: str
    depth: ContextDepth = ContextDepth.L1
    retrieval_status: str = "none"  # grounded | none | failed
    items: List[ContextProvenanceItem] = Field(default_factory=list)
    stale_filtered_count: int = 0
    conflicts_detected: List[str] = Field(default_factory=list)
    l0_summary: str = ""
    l1_context_block: str = ""
    l2_context_block: str = ""
    estimated_tokens: int = 0


_TECH_LIB_HINTS = {
    "fastapi": "fastapi",
    "apirouter": "fastapi",
    "pydantic": "fastapi",
    "python": "python",
    "asyncio": "python",
    "pytest": "python",
    "postgres": "postgresql",
    "postgresql": "postgresql",
    "sql": "postgresql",
    "docker": "docker",
    "redis": "redis",
    "react": "react",
    "next.js": "next",
    "nextjs": "next",
    "typescript": "typescript",
    "pytorch": "pytorch",
    "torch": "pytorch",
    "numpy": "numpy",
    "git": "git",
    "bash": "bash",
}


class UnifiedContextResolver:
    """
    Single read-only context resolution plane bridging AZARK Memory, Nomad, Kiwix, and Repository AST.
    Enforces token budgets, filters stale facts, resolves conflicting memories, and preserves
    explicit source provenance metadata.
    """

    def __init__(
        self,
        kb: Optional[LocalKnowledgeBase] = None,
        kiwix_tool: Optional[KiwixSearchTool] = None,
        code_adapter: Optional[LocalCodeIntelligenceAdapter] = None,
        repo_root: Optional[Path] = None,
        graph_sync: Optional[GraphMemorySync] = None,
        promoter: Optional[ControlledMemoryPromoter] = None,
        nomad_client: Optional[Any] = None,
    ):
        self.kb = kb or LocalKnowledgeBase()
        self.kiwix_tool = kiwix_tool or KiwixSearchTool()
        default_root = Path(__file__).resolve().parents[2]
        self.code_adapter = code_adapter or LocalCodeIntelligenceAdapter(
            root_path=str(repo_root or default_root)
        )
        self.graph_sync = graph_sync or GraphMemorySync()
        self.promoter = promoter or ControlledMemoryPromoter(kb=self.kb, graph_sync=self.graph_sync)
        self.nomad_client = nomad_client
        self.reranker_middleware = get_default_harness_middleware()

    async def rerank_context_items(
        self,
        query: str,
        items: List[ContextProvenanceItem],
        *,
        top_k: Optional[int] = None,
    ) -> tuple[List[ContextProvenanceItem], bool]:
        """Scores and orders resolved context items via System-1 Hook 4; falls back safely."""
        if len(items) <= 1:
            return items, False
        passages = [
            {
                "text": f"[{it.source_tier}] {it.title}: {it.excerpt}",
                "source_id": it.source_id,
            }
            for it in items
        ]
        try:
            ranked = await self.reranker_middleware.rerank_passages(
                query=query,
                passages=passages,
                top_k=top_k or len(items),
            )
            if not ranked:
                return items, False
            ordered: List[ContextProvenanceItem] = []
            seen_idx: set[int] = set()
            for r in ranked:
                if 0 <= r.index < len(items) and r.index not in seen_idx:
                    seen_idx.add(r.index)
                    base = items[r.index]
                    ordered.append(
                        base.model_copy(
                            update={"score": round(r.normalized_score, 4)}
                        )
                    )
            if top_k is None:
                for idx, base in enumerate(items):
                    if idx not in seen_idx:
                        ordered.append(base)
            return ordered, True
        except DecisionEngineError as exc:
            logger.info("System-1 context reranker skipped: %s", exc)
            return items, False

    @staticmethod
    def _extract_candidate_symbols(query: str) -> List[str]:
        """Extracts CamelCase or snake_case technical identifiers from a query."""
        camel = _CAMEL_SYM_RE.findall(query)
        snake = _SNAKE_SYM_RE.findall(query)
        stop = {"AZARK", "RoadMap", "Operator", "Lite", "Boost", "POST", "GET", "JSON", "API"}
        seen: List[str] = []
        for sym in [*camel, *snake]:
            if sym not in stop and sym not in seen:
                seen.append(sym)
        return seen[:3]

    @staticmethod
    def _detect_kiwix_filter(query: str) -> Optional[str]:
        q_lower = query.lower()
        for kw, lib in _TECH_LIB_HINTS.items():
            if kw in q_lower:
                return lib
        return None

    @staticmethod
    def _resolve_stale_and_conflicts(
        raw_items: List[ContextProvenanceItem],
        rolled_back_ids: set[str],
    ) -> tuple[List[ContextProvenanceItem], int, List[str]]:
        """
        Filters rolled-back/stale items and resolves conflicting memories on the same subject
        by preferring the newest timestamp (and higher confidence on ties).
        """
        stale_count = 0
        active_items: List[ContextProvenanceItem] = []

        for item in raw_items:
            is_rolled_back = any(rb_id and rb_id in item.source_id for rb_id in rolled_back_ids)
            if item.is_stale or is_rolled_back:
                stale_count += 1
                continue
            active_items.append(item)

        # Group memory items by normalized subject/title to detect and resolve conflicts
        by_subject: Dict[str, List[ContextProvenanceItem]] = {}
        non_subject_items: List[ContextProvenanceItem] = []

        for item in active_items:
            if item.source_tier in {"qdrant_personal", "promoted_memory"} and item.title.strip():
                key = item.title.strip().lower()
                by_subject.setdefault(key, []).append(item)
            else:
                non_subject_items.append(item)

        conflicts: List[str] = []
        resolved_subject_items: List[ContextProvenanceItem] = []

        for subj_key, group in by_subject.items():
            if len(group) == 1:
                resolved_subject_items.append(group[0])
                continue
            # Sort descending by timestamp, then confidence/score
            ordered = sorted(
                group,
                key=lambda x: (x.timestamp or "", x.confidence, x.score),
                reverse=True,
            )
            winner = ordered[0]
            superseded_excerpts = {g.excerpt.strip() for g in ordered[1:] if g.excerpt.strip() != winner.excerpt.strip()}
            if superseded_excerpts:
                note = (
                    f"Resolved conflict for '{winner.title}': selected latest entry ({winner.source_id}) "
                    f"over {len(ordered) - 1} older/conflicting record(s)."
                )
                winner.conflict_note = note
                conflicts.append(note)
            resolved_subject_items.append(winner)

        final_items = [*resolved_subject_items, *non_subject_items]
        return final_items, stale_count, conflicts

    async def resolve(
        self,
        query: str,
        depth: ContextDepth = ContextDepth.L1,
        limit: int = 4,
        include_kiwix: bool = True,
        include_code: bool = True,
        include_graph: bool = True,
        include_nomad: bool = True,
    ) -> ResolvedContextPackage:
        cleaned_query = query.strip()
        if not cleaned_query:
            return ResolvedContextPackage(query="", depth=depth, retrieval_status="none")

        items: List[ContextProvenanceItem] = []
        qdrant_failed = False

        # Collect rolled-back promotion IDs so stale/reverted memories never leak
        all_promotions = self.promoter.list_promotions(include_rolled_back=True)
        rolled_back_ids = {p.promotion_id for p in all_promotions if p.status == "ROLLED_BACK"}

        # 0. Active ControlledMemoryPromoter records matching query tokens (works offline too)
        q_tokens = set(_QUERY_TOKEN_RE.findall(cleaned_query.lower()))
        for prom in all_promotions:
            if prom.status != "ACTIVE":
                continue
            haystack = f"{prom.subject} {prom.content}".lower()
            if q_tokens and any(tok in haystack for tok in q_tokens):
                items.append(
                    ContextProvenanceItem(
                        source_tier="promoted_memory",
                        source_id=f"promoted:{prom.promotion_id}:{prom.source_ref}",
                        title=prom.subject,
                        score=0.95,
                        confidence=0.95,
                        timestamp=prom.promoted_at,
                        sensitivity=prom.sensitivity,
                        excerpt=prom.content,
                    )
                )

        candidate_symbols = self._extract_candidate_symbols(cleaned_query)
        lib_filter = self._detect_kiwix_filter(cleaned_query) if include_kiwix else None
        tx = normalize_instruction_to_english(cleaned_query)
        raw_en = tx.english_text if tx.translation_applied else cleaned_query
        semantic_query = raw_en.split("\n\n[System Directive:", 1)[0].strip()

        async def _fetch_qdrant() -> List[Dict[str, Any]]:
            return await self.kb.query(semantic_query, limit=limit)

        async def _fetch_ast() -> List[tuple[str, Any]]:
            if not include_code or not candidate_symbols:
                return []
            outs = await asyncio.gather(
                *(asyncio.to_thread(self.code_adapter.find_symbol, sym) for sym in candidate_symbols),
                return_exceptions=True,
            )
            return list(zip(candidate_symbols, outs))

        async def _fetch_kiwix() -> Any:
            if not lib_filter:
                return None
            kiwix_query = candidate_symbols[0] if candidate_symbols else cleaned_query
            return await asyncio.to_thread(
                self.kiwix_tool.execute,
                query=kiwix_query,
                archive_filter=lib_filter,
                limit=3,
            )

        async def _fetch_nomad() -> Any:
            if include_nomad and self.nomad_client is not None and hasattr(self.nomad_client, "search"):
                return await self.nomad_client.search(cleaned_query, limit=limit)
            return None

        # 1-4. Execute Qdrant, Code AST, Kiwix, and Nomad lookups concurrently
        qdrant_res, ast_res, kiwix_res, nomad_res = await asyncio.gather(
            _fetch_qdrant(),
            _fetch_ast(),
            _fetch_kiwix(),
            _fetch_nomad(),
            return_exceptions=True,
        )

        # 1. Personal & Architectural Vector Knowledge (Qdrant)
        if isinstance(qdrant_res, Exception):
            qdrant_failed = True
            logger.debug(f"Qdrant retrieval skipped in ContextResolver: {qdrant_res}")
        else:
            for h in qdrant_res or []:
                score_val = float(h.get("score") or 0.0)
                is_stale = bool(h.get("is_stale", False)) or str(h.get("status", "")).lower() in {"stale", "rolled_back"}
                items.append(
                    ContextProvenanceItem(
                        source_tier="qdrant_personal",
                        source_id=str(h.get("source") or "local_kb"),
                        title=str(h.get("section_path") or h.get("document_title") or h.get("source") or "AZARK Doc"),
                        score=score_val,
                        confidence=float(h.get("confidence") or max(0.5, min(1.0, score_val))),
                        timestamp=str(h.get("promoted_at") or h.get("timestamp") or datetime.now(timezone.utc).isoformat()),
                        sensitivity=str(h.get("sensitivity") or "internal"),
                        is_stale=is_stale,
                        excerpt=str(h.get("text") or h.get("content") or "").strip(),
                    )
                )

        # 2. Local Repository Code Intelligence (AST Symbol Lookup)
        if isinstance(ast_res, Exception):
            logger.debug(f"Code AST lookup failed: {ast_res}")
        else:
            for sym, sym_out in ast_res or []:
                if isinstance(sym_out, Exception):
                    logger.debug(f"Code AST lookup failed for {sym}: {sym_out}")
                    continue
                if isinstance(sym_out, str) and "found in:" in sym_out:
                    matched_files = [
                        line.split("found in:", 1)[1].strip()
                        for line in sym_out.splitlines()
                        if "found in:" in line
                    ][:4]
                    items.append(
                        ContextProvenanceItem(
                            source_tier="code_ast",
                            source_id=matched_files[0] if matched_files else sym,
                            title=f"Symbol '{sym}'",
                            score=0.88,
                            confidence=0.92,
                            sensitivity="internal",
                            excerpt=f"Symbol `{sym}` defined/referenced in: {', '.join(matched_files)}",
                        )
                    )

        # 3. Offline Reference Vault (Kiwix ZIMs) when technical library hint is present
        if lib_filter:
            if isinstance(kiwix_res, Exception):
                logger.debug(f"Kiwix lookup skipped in ContextResolver: {kiwix_res}")
            elif kiwix_res is not None and kiwix_res.success and isinstance(kiwix_res.data, dict):
                kiwix_query = candidate_symbols[0] if candidate_symbols else cleaned_query
                art_excerpt = str(kiwix_res.data.get("article_excerpt") or "").strip()
                art_title = str(kiwix_res.data.get("article_title") or kiwix_query).strip()
                if art_excerpt:
                    items.append(
                        ContextProvenanceItem(
                            source_tier="kiwix_offline",
                            source_id=f"kiwix:{lib_filter}/{art_title}",
                            title=art_title,
                            score=0.84,
                            confidence=0.90,
                            sensitivity="public_reference",
                            excerpt=art_excerpt[:1400],
                        )
                    )

        # 4. Nomad Offline Knowledge Integration (when configured)
        if isinstance(nomad_res, Exception):
            logger.debug(f"Nomad lookup skipped in ContextResolver: {nomad_res}")
        elif nomad_res:
            for nh in nomad_res:
                items.append(
                    ContextProvenanceItem(
                        source_tier="nomad_knowledge",
                        source_id=str(nh.get("source_id") or nh.get("id") or "nomad"),
                        title=str(nh.get("title") or "Nomad Knowledge"),
                        score=float(nh.get("score") or 0.80),
                        confidence=float(nh.get("confidence") or 0.85),
                        timestamp=str(nh.get("timestamp") or datetime.now(timezone.utc).isoformat()),
                        sensitivity=str(nh.get("sensitivity") or "public_reference"),
                        excerpt=str(nh.get("excerpt") or nh.get("content") or "").strip(),
                    )
                )

        # 5. Neo4j Structural Graph (1-hop provenance around symbols, files & query tokens)
        if include_graph:
            try:
                seed_candidates: List[str] = []
                for sym in candidate_symbols:
                    if sym not in seed_candidates:
                        seed_candidates.append(sym)
                for it in items:
                    if it.source_id and it.source_id not in seed_candidates:
                        seed_candidates.append(it.source_id)
                for tok in _GRAPH_SEED_RE.findall(cleaned_query):
                    if tok not in seed_candidates:
                        seed_candidates.append(tok)

                graph_hits = await self.graph_sync.resolve_related_subgraph(seed_candidates, limit=limit)
                for gh in graph_hits:
                    items.append(
                        ContextProvenanceItem(
                            source_tier="neo4j_graph",
                            source_id=gh.entity_id,
                            title=f"{gh.neighbor_label} '{gh.neighbor_id}' ({gh.relation})",
                            score=gh.score,
                            confidence=gh.score,
                            sensitivity="internal",
                            excerpt=(
                                f"Entity `{gh.entity_id}` ({gh.entity_kind}) connected via `{gh.relation}` "
                                f"to {gh.neighbor_label} `{gh.neighbor_id}` ({gh.neighbor_title}, status={gh.neighbor_status})"
                            ),
                        )
                    )
            except Exception as exc:
                logger.debug(f"Neo4j graph lookup skipped in ContextResolver: {exc}")

        # Apply stale-fact filtering and deterministic memory conflict resolution
        items, stale_filtered, conflicts_detected = self._resolve_stale_and_conflicts(
            items,
            rolled_back_ids=rolled_back_ids,
        )

        if not items:
            return ResolvedContextPackage(
                query=cleaned_query,
                depth=depth,
                retrieval_status="failed" if qdrant_failed else "none",
                items=[],
                stale_filtered_count=stale_filtered,
                conflicts_detected=conflicts_detected,
                l0_summary="No grounded context matched above threshold.",
                l1_context_block="",
                l2_context_block="",
                estimated_tokens=0,
            )

        # Build L0 (Provenance index), L1 (Distilled context), and L2 (Expanded context)
        l0_lines = [
            f"- [{it.source_tier}] {it.source_id} ({it.title}, conf={it.confidence:.2f}, ts={it.timestamp})"
            for it in items
        ]
        l0_summary = "\n".join(l0_lines)

        l1_blocks: List[str] = []
        l2_blocks: List[str] = []
        for it in items[:6]:
            snippet_l1 = it.excerpt[:380].replace("\n", " ").strip()
            l1_blocks.append(f"[{it.source_tier} | {it.source_id} | {it.title}]: {snippet_l1}")
            l2_blocks.append(f"### [{it.source_tier}] {it.source_id} — {it.title}\n{it.excerpt[:1200]}")

        l1_text = "\n".join(l1_blocks)
        l2_text = "\n\n".join(l2_blocks)

        active_text = (
            l0_summary
            if depth == ContextDepth.L0
            else (l2_text if depth == ContextDepth.L2 else l1_text)
        )
        est_tokens = max(1, len(active_text) // 4)

        return ResolvedContextPackage(
            query=cleaned_query,
            depth=depth,
            retrieval_status="grounded",
            items=items,
            stale_filtered_count=stale_filtered,
            conflicts_detected=conflicts_detected,
            l0_summary=l0_summary,
            l1_context_block=l1_text,
            l2_context_block=l2_text,
            estimated_tokens=est_tokens,
        )
