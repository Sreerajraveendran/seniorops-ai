"""Structured JSON logging + Prometheus metrics."""

from __future__ import annotations

import json
import logging
import sys
import time

from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter("seniorops_http_requests_total", "HTTP requests", ["path", "method", "status"])
HTTP_LATENCY = Histogram(
    "seniorops_http_request_seconds",
    "HTTP latency",
    ["path"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)
LLM_LATENCY = Histogram(
    "seniorops_llm_call_seconds",
    "LLM call latency",
    ["provider", "model"],
    buckets=(0.5, 1, 2, 5, 10, 20, 40, 80, 160, 300),
)
LLM_TOKENS = Counter("seniorops_llm_tokens_total", "LLM tokens", ["provider", "model", "kind"])
LLM_ERRORS = Counter("seniorops_llm_errors_total", "LLM errors", ["provider"])
TOOL_CALLS = Counter("seniorops_tool_calls_total", "Tool calls", ["tool", "status"])
AGENT_TURNS = Counter("seniorops_agent_turns_total", "Agent turns", ["outcome"])


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("session_id", "request_id", "path", "status", "duration_ms", "tool", "provider"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
