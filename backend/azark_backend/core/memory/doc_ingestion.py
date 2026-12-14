"""
AZARK OS — Local Document Ingestion Engine (AG10-06).
Structure-aware Markdown parser, deterministic chunker, and idempotent Qdrant upsert pipeline.
Executes 100% offline with zero remote telemetry.
"""

import hashlib
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from qdrant_client.models import PointStruct

from core.memory.local_kb import LocalKnowledgeBase

logger = logging.getLogger("AZARK.Memory.Ingestion")


class MarkdownDocumentParser:
    """Parses markdown files while preserving headings, code blocks, and logical sections."""

    @staticmethod
    def compute_sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def extract_document_title(content: str, fallback: str) -> str:
        for line in content.splitlines():
            line_str = line.strip()
            if line_str.startswith("# "):
                return line_str[2:].strip()
        return fallback

    @classmethod
    def parse_and_chunk(
        cls,
        file_path: Path,
        repo_root: Path,
        target_chunk_size: int = 650,
        chunk_overlap: int = 80,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        raw_text = file_path.read_text(encoding="utf-8", errors="replace")
        relative_path = str(file_path.resolve().relative_to(repo_root.resolve()))
        document_hash = cls.compute_sha256(raw_text)
        document_title = cls.extract_document_title(raw_text, file_path.stem)
        document_id = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:16]

        doc_meta = {
            "document_id": document_id,
            "source_path": relative_path,
            "source_name": file_path.name,
            "document_title": document_title,
            "document_hash": document_hash,
            "total_chars": len(raw_text),
        }

        # Structure-aware section segmentation based on Markdown Headings
        lines = raw_text.splitlines()
        sections: List[Dict[str, Any]] = []
        current_heading_path = [document_title]
        current_lines: List[str] = []

        heading_regex = re.compile(r"^(#{1,6})\s+(.+)$")

        for line in lines:
            match = heading_regex.match(line)
            if match:
                if current_lines:
                    text_block = "\n".join(current_lines).strip()
                    if text_block:
                        sections.append({
                            "section_path": " > ".join(current_heading_path),
                            "text": text_block,
                        })
                    current_lines = []

                level = len(match.group(1))
                heading_text = match.group(2).strip()
                # Maintain breadcrumb hierarchy
                if level == 1:
                    current_heading_path = [heading_text]
                else:
                    current_heading_path = current_heading_path[: level - 1] + [heading_text]
            else:
                current_lines.append(line)

        if current_lines:
            text_block = "\n".join(current_lines).strip()
            if text_block:
                sections.append({
                    "section_path": " > ".join(current_heading_path),
                    "text": text_block,
                })

        # Slide-window chunking within section boundaries
        chunks: List[Dict[str, Any]] = []
        chunk_counter = 0

        for sec in sections:
            sec_text = sec["text"]
            sec_path = sec["section_path"]

            # If section fits in single chunk
            if len(sec_text) <= target_chunk_size:
                c_hash = cls.compute_sha256(sec_text)
                chunks.append({
                    "chunk_index": chunk_counter,
                    "section_path": sec_path,
                    "content": sec_text,
                    "content_hash": c_hash,
                })
                chunk_counter += 1
                continue

            # Section is larger: split by paragraphs with overlap
            paragraphs = re.split(r"\n\s*\n", sec_text)
            curr_chunk = ""
            for p in paragraphs:
                p_clean = p.strip()
                if not p_clean:
                    continue

                if len(curr_chunk) + len(p_clean) + 2 <= target_chunk_size:
                    curr_chunk = f"{curr_chunk}\n\n{p_clean}".strip()
                else:
                    if curr_chunk:
                        c_hash = cls.compute_sha256(curr_chunk)
                        chunks.append({
                            "chunk_index": chunk_counter,
                            "section_path": sec_path,
                            "content": curr_chunk,
                            "content_hash": c_hash,
                        })
                        chunk_counter += 1
                        # Retain tail for overlap
                        overlap_seed = curr_chunk[-chunk_overlap:] if len(curr_chunk) > chunk_overlap else ""
                        curr_chunk = f"{overlap_seed}\n\n{p_clean}".strip()
                    else:
                        # Single paragraph exceeds chunk size: slice cleanly
                        step = target_chunk_size - chunk_overlap
                        for start_idx in range(0, len(p_clean), step):
                            slice_text = p_clean[start_idx : start_idx + target_chunk_size].strip()
                            if slice_text:
                                c_hash = cls.compute_sha256(slice_text)
                                chunks.append({
                                    "chunk_index": chunk_counter,
                                    "section_path": sec_path,
                                    "content": slice_text,
                                    "content_hash": c_hash,
                                })
                                chunk_counter += 1
                        curr_chunk = ""

            if curr_chunk:
                c_hash = cls.compute_sha256(curr_chunk)
                chunks.append({
                    "chunk_index": chunk_counter,
                    "section_path": sec_path,
                    "content": curr_chunk,
                    "content_hash": c_hash,
                })
                chunk_counter += 1

        doc_meta["total_chunks"] = len(chunks)
        return doc_meta, chunks


class LocalDocIngestionPipeline:
    """Orchestrates document discovery, parsing, diff evaluation, and batch upsert."""

    def __init__(self, repo_root: Path, kb: Optional[LocalKnowledgeBase] = None):
        self.repo_root = repo_root.resolve()
        self.kb = kb or LocalKnowledgeBase()

    def discover_markdown_sources(self) -> List[Path]:
        """Discovers authorized Markdown files strictly from docs/ and backend/azark_backend/docs/."""
        allowlist_dirs = [
            self.repo_root / "docs",
            self.repo_root / "backend" / "azark_backend" / "docs",
            self.repo_root / "data" / "nomad_docs",
        ]
        discovered: List[Path] = []
        for d in allowlist_dirs:
            if d.exists() and d.is_dir():
                for p in sorted(d.rglob("*.md")):
                    if p.is_file() and not p.is_symlink():
                        discovered.append(p)
        return discovered

    async def ingest_document(
        self,
        file_path: Path,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Processes a single markdown document with strict idempotency."""
        doc_meta, chunks = MarkdownDocumentParser.parse_and_chunk(file_path, self.repo_root)
        document_id = doc_meta["document_id"]
        document_hash = doc_meta["document_hash"]

        if dry_run:
            return {
                "source_path": doc_meta["source_path"],
                "document_title": doc_meta["document_title"],
                "status": "dry_run",
                "chunks_count": len(chunks),
                "action": "would_process",
            }

        # Differential check against existing chunks in Qdrant
        existing_chunks = await self.kb.get_existing_document_chunks(document_id)
        if existing_chunks:
            # Check if document hash matches stored state
            first_chunk_payload = next(iter(existing_chunks.values()))
            stored_doc_hash = first_chunk_payload.get("document_hash")
            if stored_doc_hash == document_hash and len(existing_chunks) == len(chunks):
                return {
                    "source_path": doc_meta["source_path"],
                    "document_title": doc_meta["document_title"],
                    "status": "unchanged",
                    "chunks_count": len(chunks),
                    "action": "skipped_identical",
                }

        # Prepare new Points with deterministic UUID5 IDs
        points_to_upsert: List[PointStruct] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        new_point_ids = set()

        for c in chunks:
            chunk_seed = f"{document_id}:{c['chunk_index']}:{c['content_hash']}"
            point_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, chunk_seed))
            new_point_ids.add(point_uuid)

            vector = await self.kb.get_embedding(c["content"])
            payload = {
                "document_id": document_id,
                "document_hash": document_hash,
                "document_title": doc_meta["document_title"],
                "source_path": doc_meta["source_path"],
                "source_name": doc_meta["source_name"],
                "section_path": c["section_path"],
                "chunk_index": c["chunk_index"],
                "chunk_count": len(chunks),
                "content": c["content"],
                "content_hash": c["content_hash"],
                "embedding_model": self.kb.embed_model,
                "ingested_at": now_iso,
            }
            points_to_upsert.append(PointStruct(id=point_uuid, vector=vector, payload=payload))

        # Upsert new batch
        upserted_count = await self.kb.upsert_points(points_to_upsert)

        # Remove stale points from previous edits if any
        stale_ids = [pid for pid in existing_chunks.keys() if pid not in new_point_ids]
        if stale_ids:
            await self.kb.delete_points_by_ids(stale_ids)

        return {
            "source_path": doc_meta["source_path"],
            "document_title": doc_meta["document_title"],
            "status": "ingested",
            "chunks_count": upserted_count,
            "stale_pruned": len(stale_ids),
            "action": "upserted",
        }

    async def run_full_ingestion(self, dry_run: bool = False) -> Dict[str, Any]:
        """Runs batch ingestion across all discovered markdown files."""
        sources = self.discover_markdown_sources()
        results: List[Dict[str, Any]] = []
        stats = {
            "total_sources": len(sources),
            "processed": 0,
            "unchanged": 0,
            "failed": 0,
            "chunks_total": 0,
        }

        for src in sources:
            try:
                res = await self.ingest_document(src, dry_run=dry_run)
                results.append(res)
                if res["status"] == "unchanged":
                    stats["unchanged"] += 1
                else:
                    stats["processed"] += 1
                stats["chunks_total"] += res.get("chunks_count", 0)
            except Exception as exc:
                logger.error(f"Failed to ingest {src}: {exc}")
                stats["failed"] += 1
                results.append({
                    "source_path": str(src),
                    "status": "error",
                    "error": str(exc),
                })

        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "dry_run": dry_run,
            "stats": stats,
            "details": results,
        }
