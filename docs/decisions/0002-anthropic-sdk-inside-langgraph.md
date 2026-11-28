# 0002 Plain Anthropic SDK inside LangGraph nodes, behind a ChatModel seam

Status: accepted

## Context
LangGraph pairs naturally with LangChain chat models, but those wrap the Messages API and lag
behind it: adaptive thinking, effort, preserved thinking blocks, mid-conversation system
messages and exact cache-token usage all matter here. Tests must run without network.

## Decision
LangGraph owns the loop and state; model calls inside nodes go through a small `ChatModel`
protocol (`contracts/model.py`) whose production implementation streams the official
`anthropic` SDK (2.14) and whose test implementation (`FakeChatModel`) is scripted. Messages
and content blocks stay in Anthropic wire format end to end, so assistant content, thinking
blocks included, is stored and replayed byte for byte. The SDK's own OpenTelemetry spans are
disabled so our tracer is the single source of token usage.

## Consequences
Full access to current API features and exact usage numbers; no LangChain dependency in the
loop. We own message formatting and must keep history append-only ourselves.
