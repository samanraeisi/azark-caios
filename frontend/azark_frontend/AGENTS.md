<!-- BEGIN:nextjs-agent-rules -->
# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` before writing any code. Heed deprecation notices.
<!-- END:nextjs-agent-rules -->

# Frontend Redesign Boundaries

- Treat repository-root `/DESIGN.md` as the visual and token contract.
- NEVER weaken authentication, authorization, error handling, or fail-closed
  behavior to make a screen appear successful.
- NEVER write directly to the main worktree during an autonomous redesign.
- NEVER place Persian-script characters in chat components; preserve the
  existing zero-Persian chat invariant.
- ALWAYS inspect callers, data ownership, hooks, and existing tests before
  changing presentation.
- ALWAYS separate business logic, API calls, React Query, and domain state into
  custom hooks or services before a presentation-only redesign.
- ALWAYS lock and test public props contracts before changing JSX or CSS.
- ALWAYS support keyboard use, visible focus, reduced motion, RTL/LTR parity,
  and WCAG 2.2 AA contrast and semantics.
- Keep each redesign to one domain slice and one active styling/motion system.
- Do not copy secrets or the main worktree's `.env` into a redesign worktree.

## Verification

Run `npm run typecheck` and `npm test` from `frontend/azark_frontend`.
Run the project's `axe-core`/Playwright audit for WCAG 2.2 AA and inspect
accessibility boxes at the target viewport. A screenshot or VLM review does not
replace automated checks. Resolve all P0/P1 findings and report any remaining
P2 findings in the HITL review packet.
