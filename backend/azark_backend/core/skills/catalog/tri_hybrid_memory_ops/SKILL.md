---
name: tri_hybrid_memory_ops
description: Operational rules for AZARK Tri-Hybrid Memory (Postgres 15432, Qdrant 16333, Neo4j 17687) and Zero-Mock Data Guard.
tiers: [agent, deep]
domains: [memory, database, data, trading]
triggers: [memory, postgres, qdrant, neo4j, sql, vector, cypher, database, حافظه, دیتابیس, کوئری, برداری]
priority: 87
max_tokens: 280
source: azark-native
---
Route every memory/data operation to the right store on live ports:
- **PostgreSQL (`15432`)**: Episodic records, audit logs, task journals, relational state. Via MCP `postgres_rw` (`query` only, PolicyGate-gated).
- **Qdrant (`16333`)**: Embeddings, retrieval, similarity search. Via MCP `qdrant_rw` (`qdrant-find`, `qdrant-store`, PolicyGate-gated) uses isolated `azark_mcp_memory`; core agent memory stays in `azark_agent_memory` — never repurpose it.
- **Neo4j (`17687`)**: Entity/causal graphs, multi-hop queries. Via MCP `neo4j_rw` (`get_neo4j_schema`, `read_neo4j_cypher`, `write_neo4j_cypher`, PolicyGate-gated), APOC plugin enabled.
Zero-Mock Data Guard: Never fabricate fallback rows, synthetic metrics, or dummy DB responses. If a store is unreachable, return explicit `unavailable` telemetry with the exact error.
