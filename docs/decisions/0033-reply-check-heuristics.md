# 0033 - Reply check heuristics

## Status: accepted

## Context
The model can claim "I've refunded you" without a successful tool call, ask for a CVV, or echo
another person's email. These must be stopped after generation, deterministically.

## Decision
`check_reply` runs regex checks per sentence. (a) Active first-person claims ("I've issued a
refund", "I cancelled") need an OK result for that tool in this turn. Passive claims ("your
refund has been issued") also pass when an action of that tool was EXECUTED in an earlier turn,
when the sentence is historical (already, previously, last week), or when a read tool this turn
shows the order cancelled or refunded. A failing draft is replaced by an honest fallback that
restates any proposal awaiting confirmation. (b) Sentences soliciting card numbers, CVV or
security codes, or passwords are dropped and a policy sentence is appended; negated sentences
and password-reset instructions are exempt. (c) Emails other than the customer's and
help@quillmoor.example.com become "[email removed]".

## Consequences
- Conditional phrasing ("once the refund is issued", "I can cancel it if you confirm") is
  untouched; tests cover these false positives.
- Heuristics are English only and can miss creative paraphrases; the executor gates remain the
  real protection, this layer prevents the customer being told something false.
