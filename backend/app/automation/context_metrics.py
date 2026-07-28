"""Structured observability counters for context-aware routing (PR7).

Emits log lines suitable for scraping / log-based metrics. No external
dashboard dependency — ops docs describe how to watch these in taj-dev/prod
logs. Never raises into the request path.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("app.automation.context_metrics")

# Counter names (stable for dashboards / grep):
#   context.reuse — follow-up answered from active result set (no new tool)
#   context.unnecessary_tool — legacy would search; classifier said reuse
#   context.wrong_integration — misroute guard fired / shadow disagree on source
#   context.clarification — ambiguity ask returned
#   context.correction — user corrected back to prior source/list
#   context.email_to_calendar — email→calendar bridge engaged


def incr(name: str, **fields: Any) -> None:
    try:
        extras = " ".join(f"{k}={v!r}" for k, v in fields.items() if v is not None)
        log.info("context_metric name=%s %s", name, extras)
    except Exception:  # noqa: BLE001
        pass
