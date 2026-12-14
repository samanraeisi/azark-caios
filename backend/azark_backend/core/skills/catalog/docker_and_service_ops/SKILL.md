---
name: docker_and_service_ops
description: Local service health, Docker container recovery, and RTX 2050 4GB VRAM resource discipline.
tiers: [agent, deep]
domains: [ops, sre, docker, infra]
triggers: [docker, container, port, vram, gpu, ollama, airllm, postgres, qdrant, neo4j, service, داکر, کانتینر, پورت, سرویس, کارت گرافیک]
priority: 88
max_tokens: 270
source: azark-native
---
Operate AZARK local infrastructure safely on the 12-core / RTX 2050 (4GB VRAM) host:
1. Authoritative local ports: FastAPI `8000`, Next.js `3000`, PostgreSQL `15432`, Qdrant `16333`, Neo4j `17687`, Ollama `11434`.
2. Respect the 4GB VRAM ceiling: never run heavy concurrent GPU models simultaneously; keep AirLLM 27B strictly owner-escalated and verify GPU lease state before heavy inference.
3. Diagnose container issues with `docker ps`, `docker logs --tail 80`, and health endpoints before restarting services.
4. Never wipe persistent volumes (`azark_data`, `data/kiwix_zim`, `~/.azark/`) during troubleshooting.
