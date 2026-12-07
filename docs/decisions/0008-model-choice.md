# 0008 Models: Haiku 5.5 routes, Opus 5.5 resolves, Sonnet 5.5 judges

Status: accepted

## Context
The design calls for a cheaper routing model and a stronger resolution model, both configurable,
with IDs only from the environment.

## Decision
`.env.example` sets `ROUTER_MODEL=claude-haiku-5-5` (structured-output intent classification,
low effort), `RESOLVER_MODEL=claude-opus-5-5` (tool loop, medium effort, adaptive thinking is
always on for this model), and `JUDGE_MODEL` / `SIMULATOR_MODEL=claude-sonnet-5-5` for evals,
so the judge is a different model from the one it grades. The code has no model defaults and
fails fast when they are missing. Prices live in `config/pricing.yaml`; a model without a price
yields an unknown cost rather than a wrong one.

## Consequences
Model swaps are configuration only. Eval results are reported with the model IDs used.
