# AZARK Current Architecture

**Status:** Local-first software in active development. This document describes implemented repository boundaries and explicitly excludes roadmap claims.

## Runtime boundaries

- The Python backend hosts the API and local runtime services for model routing, policy-gated tools, approvals, memory, and operator workflows.
- The Next.js console uses a server-side BFF for backend communication. The BFF accepts only loopback upstream targets, keeps backend API keys server-side, and requires a signed, expiring owner session before protected routes execute.
- Owner authentication is local to the instance. An operator can either initialize a one-time local store with an explicit principal and passphrase (scrypt-protected, exclusive-create, permanently locked after setup) or provide all environment-managed owner values. Missing paths, partial environment configuration, or weak credentials fail closed; there is no automatic login or development default.
- Owner sessions are principal-bound, signed, and short-lived. Logout clears the cookie and revokes its token in the configured local persistent revocation directory.
- The Haven mobile application is a prototype. Its source manifest currently contains no approved model entries and no binary weights are committed. Model initialization requires a configured local source and a matching pinned SHA-256 digest.
- Local/offline behavior is the default. External model providers and integrations require explicit configuration.

## Naming and evidence

AZARK is the current project name. Historical RoadMap OS, RoadMapOperator, `roadmap_os_brain`, and RMO identifiers remain in archival documentation and compatibility-sensitive paths; their presence does not identify a separate current product.

This repository does not establish production readiness, industrial certification, complete multi-company isolation, autonomous business operation, or deployed control of physical industrial systems. Those topics remain design or roadmap areas until independently implemented and validated.
