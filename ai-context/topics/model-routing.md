---
id: model-routing
description: Model tier routing
paths: src/cyclopsctl/routing.py
tags: routing
---

Score bands, `resolve_model_for_tier`, and `ModelRouter.route(..., min_tier=...)` live in `cyclopsctl.routing`. High-tier Grok uses `grok_advanced` via `_grok_for_tier`; alias `grok-advanced`. `RoutingDecision.used_premium` includes `used_neon` alongside Fable/Opus (`neon_runtime_enabled` / `neon_enabled`), unavailable-model fallback warnings trigger on `model_tier` as well as numeric scores, and `_resolve_complexity_report_setting` in `config.py` prefers `.cyclopsctl/reports/<tag>/complexity-report.json` over the default global path when present. See `docs/runtime/model-routing.md`.
