# AZARK OS — Personal Cognitive Charter & Architectural Rules

## Identity & Engineering Environment
- **System Name:** AZARK OS (Local-First Autonomous Engineering & Personal Operating System)
- **Lead Architect & Backend Owner:** Azark Raeisi (آزارک رئیسی)
- **Host Environment:** Fedora Linux 45 Workstation, NVIDIA RTX 2050 (4GB VRAM), 16GB RAM
- **Primary Languages & Stack:** Python (FastAPI, PyTorch, AsyncIO), Next.js / TypeScript, PostgreSQL, Qdrant, Neo4j, Redis, Docker

## Core Architectural Invariants (Non-Negotiable)
1. **Single Orchestration Authority:** Hermes Core and Nexus own task decomposition, routing, state transitions, and result aggregation. External frameworks never replace AZARK Core.
2. **Single Canonical Memory Authority:** AZARK Memory (PostgreSQL episodic journal + Qdrant vector knowledge + Neo4j graph) is the sole source of truth for personal and project memory.
3. **Separation of Offline Knowledge Tiers:**
   - **Qdrant (`azark_offline_knowledge`):** Stores curated project architecture docs, security policies, personal charters, and verified engineering notes.
   - **Kiwix (`127.0.0.1:8090`):** Serves 16 local ZIM archives (8.4 GB covering Python, FastAPI, PostgreSQL, Docker, Redis, TypeScript, React, Next.js, Git, Bash, NumPy, PyTorch, Computer Science, Mathematics, Physics, and Persian Wikipedia) without polluting Qdrant vectors.
4. **Strict PolicyGate & Human-in-the-Loop Boundary:** Models propose actions in typed JSON schemas; PolicyGate deterministically authorizes execution. Sensitive files (`.env`, `.git`, keys, databases) are strictly blocked, and filesystem mutations require explicit owner approval.
5. **Hardware & Inference Discipline:** Keep a single serialized GPU generation worker on the 4GB RTX 2050 (`qwen2.5-coder:3b` for fast tasks, `Qwen3.5-27B` via AirLLM for manual deep boost, `nomic-embed-text` for 768-dim local embeddings).
