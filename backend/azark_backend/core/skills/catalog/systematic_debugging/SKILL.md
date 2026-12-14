---
name: systematic_debugging
description: Four-phase scientific root-cause debugging protocol banning guesswork fixes.
tiers: [deep, agent]
domains: [general, dev, sre, ops]
triggers: [bug, error, fail, crash, traceback, fix, debug, broken, timeout, خطا, باگ, دیباگ, مشکل, کرش]
priority: 90
max_tokens: 300
source: obra/superpowers-adapted
---
Never patch symptoms blindly. Follow all 4 phases in order:
1. **Reproduce & Capture**: Run the exact failing command or endpoint and read the full error/traceback.
2. **Isolate Root Cause**: Trace the failing code path (use `codebase_memory__trace_path` or `ast_grep`) until you point to the exact offending line and state.
3. **Single Minimal Hypothesis**: Form one falsifiable hypothesis and apply the smallest surgical fix addressing the root cause.
4. **Verify & Guard**: Re-run the failing reproduction PLUS related regression tests. If the fix fails twice, stop and re-evaluate assumptions instead of stacking workarounds.
