# Requests from the agent track

## 1. `ModelCall.tool_choice` (contracts/model.py)

Why: the step-cap final call must keep the tool list (cache prefix and thinking binding) yet be
unable to call tools; the API allows `tool_choice={"type": "none"}` on Opus 5.5.
Worked around locally with `agent.models.ResolveCall(ModelCall)` (adds the field) and
`AnthropicChatModel` forwarding it. When merged, delete `ResolveCall` and use `ModelCall`.

```diff
 class ModelCall(BaseModel):
@@
     max_tokens: int = 4096
+    tool_choice: dict[str, Any] | None = Field(
+        default=None, description='e.g. {"type": "none"}; forced any/tool is a 400 on Opus 5.5'
+    )
```

No other contract, config, dependency or wiring change is required.
