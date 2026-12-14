#!/usr/bin/env python3
"""
AZARK OS — CLI Runner for Local Document Ingestion.
Usage:
    python scripts/ingest_docs.py [--dry-run]
"""

import argparse
import asyncio
import sys
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_dir))

# Robust Git repository root discovery
def get_repo_root() -> Path:
    curr = Path(__file__).resolve()
    for parent in [curr, *curr.parents]:
        if (parent / ".git").is_dir():
            return parent
    return backend_dir.parents[1]

repo_root = get_repo_root()

import os
env_file = backend_dir / ".env"
if env_file.exists():
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from core.memory.doc_ingestion import LocalDocIngestionPipeline
from core.memory.local_kb import LocalKnowledgeBase


async def main():
    parser = argparse.ArgumentParser(description="AZARK OS Local Document Ingestion CLI")
    parser.add_argument("--dry-run", action="store_true", help="Parse and preview chunks without writing to Qdrant")
    args = parser.parse_args()

    kb = LocalKnowledgeBase()
    pipeline = LocalDocIngestionPipeline(repo_root=repo_root, kb=kb)

    print("==================================================================")
    print(f"AZARK OS — LOCAL DOCUMENT INGESTION (Mode: {'DRY-RUN' if args.dry_run else 'PERSISTENT UPSERT'})")
    print(f"Repository Root:   {repo_root}")
    print("==================================================================")

    init_stats = await kb.initialize()
    print(f"Target Collection: {init_stats['collection_name']} (Dim: {init_stats['vector_size']}, Storage: {init_stats['storage_mode']})")
    print(f"Storage Path:      {init_stats['storage_path']}\n")

    report = await pipeline.run_full_ingestion(dry_run=args.dry_run)
    stats = report["stats"]

    print("INGESTION STATUS REPORT")
    print("------------------------------------------------------------------")
    print(f"Source Documents Discovered: {stats['total_sources']}")
    print(f"Documents Processed:         {stats['processed']}")
    print(f"Documents Unchanged/Skipped: {stats['unchanged']}")
    print(f"Documents Failed:            {stats['failed']}")
    print(f"Total Chunks Generated:      {stats['chunks_total']}")
    print("------------------------------------------------------------------")

    for item in report["details"]:
        status_flag = f"[{item['status'].upper()}]"
        print(f"{status_flag:<12} {item.get('source_path', ''):<55} -> {item.get('chunks_count', 0):2d} chunks")

    await kb.close()
    print("\n[✓] Ingestion CLI execution completed cleanly.")


if __name__ == "__main__":
    asyncio.run(main())
