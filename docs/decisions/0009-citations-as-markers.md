# 0009 Citations are article-id markers validated against retrieval

Status: accepted

## Context
Policy answers must cite the articles used, and citation correctness is an eval metric.

## Decision
The agent cites with `[KB-012]` markers. The runner keeps only markers for articles actually
retrieved in the conversation and returns them as structured citations (id, title, slug); the
UI links each one to the article. The native Messages API citations feature was not used
because it couples answer formatting to search-result blocks and complicates streaming.

## Consequences
Model-agnostic and simple for evals to check. A model could cite a retrieved article that does
not support the claim; the LLM judge measures that.
