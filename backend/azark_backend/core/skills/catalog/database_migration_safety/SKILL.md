---
name: database_migration_safety
description: Plan safe, idempotent schema changes and read-first database operations.
tiers: [deep, agent]
domains: [database, mcp, ops]
triggers: [migration, schema, postgres, sql, qdrant, neo4j, cypher, backup, دیتابیس, مایگریشن, اسکیما, بکاپ]
priority: 90
max_tokens: 280
source: azark-native
---
1. Target only the relevant `azark_postgres`, `azark_qdrant`, or `azark_neo4j` store. Inspect existing schema, collections, indexes, and data with read-only queries or `EXPLAIN` before planning mutations.
2. Require PolicyGate approval for every mutating database call. Use a reviewed, bounded migration; make DDL and backfills transactional and idempotent where the backend supports it. For PostgreSQL inserts, use `ON CONFLICT DO NOTHING` when appropriate.
3. Preserve existing volumes and data. Create isolated Qdrant collections for new use cases; never overwrite or repurpose `azark_agent_memory`.
4. Verify the resulting schema and representative data read-only. Report rollback limits and any non-transactional steps before execution; never treat a backup as permission to overwrite data.
