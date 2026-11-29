# Requests from the web track

No contract, config, dependency or wiring changes are required. Everything is built on the
existing container (`sessions`, `store`, `tracer`). `HandoffService` and `ReviewService` are
created per request in `src/support_agent/api/deps.py`.

Optional, for the integrator:

1. Pricing: `config/pricing.yaml` has no entry for the devserver's fake model ids, so the
   devserver shows cost "n/a". Not needed for real runs.
2. If the agent track adds a system message on escalation, the inbox thread will show it
   automatically (system messages render as notes). Today only claim, resolve and end-chat
   add system messages.
