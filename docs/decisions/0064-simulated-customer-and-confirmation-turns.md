# 0064 - Simulated customer and scripted confirmation turns

## Status

accepted

## Context

Irreversible actions are two-phase: the tool proposes, the customer confirms in a later message,
then the tool executes. Cases must exercise that protocol like a customer would, and some
conversations (vague asks, mixed-up orders, pushback) cannot be scripted turn by turn.

## Decision

Scripted cases write confirmation as plain customer messages ("Yes, please go ahead."); an
optional `confirm: true` on a turn also presses the UI confirm button for the last proposed
action. Simulated cases give a persona, a goal and hidden facts; an LLM (`SIMULATOR_MODEL`,
purpose `simulate`, prompt `simulator_v1`) plays the customer with the roles of the transcript
flipped. It reveals facts only when asked, confirms actions that match its goal, and answers with
the stop token `<END>` (not sent) when done or after `max_turns`. A conversation that leaves the
ACTIVE state (escalated) ends the case. Fixed openings keep the first turn deterministic where the
scenario depends on it.

## Consequences

* Simulated cases are not deterministic: their pass rate is read together with the scripted
  ones, and failures keep the full transcript in the report for inspection.
* Simulator and judge spend is metered separately from the agent's cost per conversation.
* A simulator that stops early or confirms the wrong thing shows up as a failed case, not as a
  silent pass, because expectations are on final state.
