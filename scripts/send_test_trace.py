"""Send one real trace through LangfuseTracer and confirm it via the Langfuse public API.

Manual smoke test for the local stack (compose.langfuse.yaml); needs LANGFUSE_PUBLIC_KEY,
LANGFUSE_SECRET_KEY and LANGFUSE_BASE_URL in the environment or .env.

    uv run python scripts/send_test_trace.py
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from decimal import Decimal

from support_agent.config import Settings
from support_agent.contracts.model import Usage
from support_agent.observability.tracing import build_tracer


def fetch_trace(settings: Settings, trace_id: str) -> dict | None:
    assert settings.langfuse_secret_key
    token = base64.b64encode(
        f"{settings.langfuse_public_key}:{settings.langfuse_secret_key.get_secret_value()}".encode()
    ).decode()
    req = urllib.request.Request(  # noqa: S310
        f"{settings.langfuse_base_url}/api/public/traces/{trace_id}",
        headers={"Authorization": f"Basic {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            return json.load(resp)
    except Exception:
        return None


def main() -> int:
    settings = Settings()
    if not settings.tracing_enabled:
        print("Langfuse is not configured (LANGFUSE_PUBLIC_KEY / SECRET_KEY / BASE_URL).")
        return 2
    tracer = build_tracer(settings)
    with tracer.turn(
        conversation_id="smoke-conversation", customer_id=1, input_text="mail me at a@example.com"
    ) as turn:
        with tracer.span(name="route", kind="generation", model="smoke-model") as gen:
            gen.set_output("route: order_status")
            gen.set_usage(
                model="smoke-model",
                usage=Usage(input_tokens=120, output_tokens=15, cache_read_input_tokens=40),
                cost_usd=Decimal("0.0003"),
            )
        with tracer.span(name="lookup_order", kind="tool", input={"order": "QM-100001"}) as tool:
            tool.set_output({"ship_to": "214 Alder Street"})
        turn.set_output("done")
        trace_id = turn.trace_id
    tracer.flush()
    print("trace id :", trace_id)
    print("trace url:", tracer.trace_url(trace_id))
    if not trace_id:
        return 1
    for _ in range(30):
        data = fetch_trace(settings, trace_id)
        if data:
            n_obs = len(data.get("observations", []))
            print(f"found via API: name={data.get('name')} obs={n_obs}")
            print("session:", data.get("sessionId"))
            print("input:", data.get("input"))
            return 0
        time.sleep(2)
    print("trace not visible through the API within 60s")
    return 1


if __name__ == "__main__":
    sys.exit(main())
