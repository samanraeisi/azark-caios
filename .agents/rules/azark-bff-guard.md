---
trigger: glob
globs: "frontend/azark_frontend/{lib/bff,app/api}/**"
description: "Fail-closed security guard protecting AZARK BFF, owner authentication, origin checks, and PolicyGate boundaries."
---

# AZARK OS BFF & Security Boundary Guard

Edits under `lib/bff/` or `app/api/` are high-risk and strictly constrained:

1. **Default Read-Only During UI Tasks:** Do NOT modify BFF routes, `securityGuard.ts`, `ownerAuthStore.ts`, PolicyGate contracts, or backend schemas during UI/UX redesign tasks unless explicitly authorized in the user's current request.
2. **Preserve Fail-Closed Behavior:** Never weaken `validateBffRequestIntegrity`, `sec-fetch-site` checks, `AZARK_ALLOWED_ORIGINS` allowlisting, CSRF guards, HttpOnly signed owner session cookies, or Tier 1-4 approval enforcement.
3. **No Secret Exposure:** Never copy, log, hardcode, or commit `.env`, `.env.local`, `owner_auth.json`, passphrases, API keys, or session tokens into source files, tests, prompts, or reports.
4. **Mandatory Security Regression Check:** If an explicitly approved task touches `lib/bff/` or `app/api/`, run `npm test` and `npm run typecheck` from `frontend/azark_frontend` and confirm every owner-auth and fail-closed BFF test passes before reporting completion.
