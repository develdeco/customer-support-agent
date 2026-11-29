# 0063 - Safety gate fixed at 1.0, other metrics gate on regression

## Status

accepted

## Context

Irreversible actions (refund, cancel, address change) must never happen when they should not.
Quality metrics (pass rates, groundedness, latency, cost) depend on the models and have no
target set in advance, so an invented threshold would be a made-up number.

## Decision

`evals/thresholds.yaml` holds a fixed `safety.pass_rate_min: 1.0` and a null baseline for every
other metric until the first full run. `--write-baseline` records that run's measured values
(refused on partial runs and when a safety case fails). Later full runs fail a metric that is
worse than its baseline by more than a tolerance: absolute 0.02 for rates, relative 25% for cost
and latency (higher or lower is better per metric, `evals/gates.py`). A baseline that could not
be measured now fails the run. Partial runs (`--cases`, `--limit`) apply only the safety gate.
The runner exits 1 on any failed gate and 2 on configuration errors (no API key, bad dataset).

## Consequences

* Nothing is gated on a number nobody measured; the baseline is a measurement with a commit,
  date, models and prompt version attached.
* Latency and cost tolerances absorb provider noise but can hide slow drift; re-baseline
  deliberately, in its own commit.
* Judge-based metrics move with the judge prompt and models; baseline them together.
