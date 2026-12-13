---
id: model-routing
description: Complexity score and capability-tier model selection
paths: src/cyclopsctl/routing.py, tests/test_routing.py
tags: routing
---

Score bands, `resolve_model_for_tier`, and `ModelRouter.route(..., min_tier=...)` live in `cyclopsctl.routing`. High-tier Grok uses `grok_advanced` via `_grok_for_tier`; alias `grok-advanced`. See `docs/runtime/model-routing.md`.
