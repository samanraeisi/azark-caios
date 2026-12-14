---
name: rust_anything
description: Disciplined Python/TypeScript-to-Rust migration workflow using rust_anything_rw MCP tools (profile, analyze, bridge, record, diff, bench, gate).
tiers: [fast, deep]
domains: [coding, rust, performance, operator]
triggers: [rust, pyo3, napi, ffi, rust-anything, port to rust, migrate to rust, hotspot, benchmark, راست, پورت به راست, بهینه‌سازی]
priority: 88
max_tokens: 180
source: erkamyaman/rust-anything
---
1. Never rewrite code to Rust blind. Always run `profile` and `analyze` via `rust_anything_rw` first to prove a real CPU hotspot.
2. Prefer zero `unsafe` blocks. Use PyO3 for Python backend modules (targeting `.venv` Python 3.12) and napi-rs for TypeScript/Node modules.
3. Capture baseline behavior with `record` ONLY on isolated test/sandbox inputs—never against live production databases or secret credentials.
4. Before swapping any implementation, verify functional parity with `diff`, real speedup with `bench`, and pass `gate` plus existing `pytest` suites.
5. Keep Python/TS public signatures backward-compatible and preserve a clean fallback path if the native binary is unavailable.
