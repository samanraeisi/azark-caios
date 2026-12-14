"""
AZARK OS — Offline RAG & Knowledge Synthesis Pipeline (AG10-04).
Combines local Qdrant vector retrieval with local AirLLM generation.
100% offline, fail-closed, and truthful regarding source grounding.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.memory.local_kb import LocalKnowledgeBase
from core.operator.decision_engine import (
    AgentHarnessMiddleware,
    DecisionEngineError,
    get_default_harness_middleware,
)

logger = logging.getLogger("AZARK.Memory.RAG")


class OfflineRAGPipeline:
    def __init__(
        self,
        kb: Optional[LocalKnowledgeBase] = None,
        llm_provider: Optional[Any] = None,
        gen_model: str = "qwen3-1.7b",
        ollama_url: Optional[str] = None,
        reranker_middleware: Optional[AgentHarnessMiddleware] = None,
        enable_reranker: Optional[bool] = None,
    ) -> None:
        # ollama_url is accepted only as a deprecated no-op kwarg; all inference routes via AirLLM.
        self.kb = kb or LocalKnowledgeBase()
        self.llm_provider = llm_provider
        self.gen_model = gen_model
        self.reranker_middleware = reranker_middleware or get_default_harness_middleware()
        self.enable_reranker = bool(enable_reranker) if enable_reranker is not None else False

    async def answer_query(self, user_query: str, limit: int = 3) -> Dict[str, Any]:
        """
        Retrieves relevant local context and generates a grounded response offline.
        Distinguishes explicitly between grounded knowledge and unassisted inference.
        """
        retrieval_status = "none"
        hits: List[Dict[str, Any]] = []
        try:
            hits = await self.kb.query(user_query, limit=limit)
            if hits:
                retrieval_status = "grounded"
        except Exception as exc:
            logger.warning("Retrieval error: %s", exc)
            retrieval_status = "failed"

        reranked_applied = False
        if hits and self.enable_reranker and self.reranker_middleware is not None:
            try:
                passages = [
                    {
                        "text": str(h.get("text") or ""),
                        "source": h.get("source", "local_kb"),
                        "orig_score": float(h.get("score", 0.0)),
                    }
                    for h in hits
                ]
                ranked = await self.reranker_middleware.rerank_passages(
                    query=user_query,
                    passages=passages,
                    top_k=min(len(passages), max(1, limit)),
                )
                if ranked:
                    reordered: List[Dict[str, Any]] = []
                    for r in ranked:
                        orig = dict(hits[r.index]) if 0 <= r.index < len(hits) else {
                            "text": r.text,
                            "source": r.metadata.get("source", "local_kb"),
                            "score": r.normalized_score,
                        }
                        orig["rerank_score"] = r.normalized_score
                        orig["rerank_label"] = r.selected_label
                        reordered.append(orig)
                    hits = reordered
                    reranked_applied = True
            except DecisionEngineError as exc:
                logger.info("System-1 RAG reranker skipped (non-blocking): %s", exc)

        if not hits:
            fallback_msg = (
                f"[Local Knowledge Vault] Retrieval unavailable for collection '{self.kb.collection_name}'."
                if retrieval_status == "failed"
                else f"[Local Knowledge Vault] No grounded documents matched '{user_query}' in '{self.kb.collection_name}'."
            )
            return {
                "query": user_query,
                "answer": fallback_msg,
                "retrieval_status": retrieval_status,
                "model_used": self.gen_model,
                "sources": [],
            }

        context_block = "\n---\n".join(
            [f"Source: {h['source']} (Score: {h['score']:.2f})\n{h['text']}" for h in hits]
        )
        system_prompt = (
            "You are AZARK OS Offline Copilot. You operate completely disconnected from the Internet.\n"
            "Answer the user query strictly using the following retrieved knowledge context.\n"
            "If the context does not contain sufficient information, state clearly what is missing.\n\n"
            f"=== RETRIEVED CONTEXT ===\n{context_block}\n=========================="
        )

        answer = ""
        if self.llm_provider is None:
            answer = (
                "[Local AirLLM Worker Unbound] Grounded context was retrieved locally, "
                "but no AirLLM provider instance is attached to OfflineRAGPipeline."
            )
        else:
            try:
                raw = await self.llm_provider.generate(
                    prompt=user_query,
                    system_prompt=system_prompt,
                    temperature=0.2,
                    options={
                        "model": self.gen_model,
                        "max_new_tokens": 256,
                        "enable_thinking": False,
                    },
                )
                answer = (raw if isinstance(raw, str) else getattr(raw, "text", str(raw))).strip()
            except Exception as exc:
                logger.error("Local AirLLM RAG synthesis failed: %s", exc)
                answer = (
                    f"[Local Model Unavailable] AirLLM worker failed to synthesize grounded answer "
                    f"for model '{self.gen_model}': {exc}"
                )

        return {
            "query": user_query,
            "answer": answer,
            "retrieval_status": retrieval_status,
            "model_used": self.gen_model,
            "sources": [{"source": h["source"], "score": h["score"]} for h in hits],
        }
