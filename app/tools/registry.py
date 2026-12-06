"""Tool registry: definitions exposed to the model + safe execution."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.llm.base import ToolCall, ToolResult, ToolSpec
from app.memory.store import ActionStore
from app.observability import TOOL_CALLS
from app.rag.store import KnowledgeBase
from app.tools.safety import classify_command, redact, truncate

Handler = Callable[[dict[str, Any], "ToolContext"], Awaitable[str]]


@dataclass
class ToolContext:
    settings: Settings
    kb: KnowledgeBase
    actions: ActionStore
    session_id: str
    user_id: str = ""


@dataclass
class Tool:
    spec: ToolSpec
    handler: Handler


async def run_subprocess(argv: list[str], timeout: float = 30, cwd: str | None = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=cwd
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        return 124, f"timed out after {timeout}s"
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- handlers


async def search_knowledge(args: dict[str, Any], ctx: ToolContext) -> str:
    hits = ctx.kb.search(str(args.get("query", "")), k=int(args.get("k", 4)))
    if not hits:
        return "No matching runbooks found. Answer from expertise and say no internal runbook matched."
    return "\n\n---\n\n".join(
        f"[source: {c.source} > {c.heading}] (score {s:.2f})\n{c.text}" for c, s in hits
    )


_LINTERS: dict[str, tuple[str, list[str]]] = {
    "hadolint": ("Dockerfile", ["hadolint", "--no-color", "{file}"]),
    "shellcheck": ("script.sh", ["shellcheck", "-f", "gcc", "{file}"]),
    "yamllint": ("file.yaml", ["yamllint", "-f", "parsable", "{file}"]),
    "kubeconform": (
        "manifest.yaml",
        ["kubeconform", "-strict", "-summary", "-ignore-missing-schemas", "{file}"],
    ),
    "tflint": ("main.tf", ["tflint", "--format", "compact", "--chdir", "{dir}"]),
    "checkov": ("main.tf", ["checkov", "--quiet", "--compact", "-d", "{dir}"]),
    "actionlint": ("workflow.yml", ["actionlint", "-no-color", "{file}"]),
}


async def run_linter(args: dict[str, Any], ctx: ToolContext) -> str:
    linter = str(args.get("linter", ""))
    content = str(args.get("content", ""))
    if linter not in _LINTERS:
        return f"Unknown linter. Available: {', '.join(_LINTERS)}"
    filename, template = _LINTERS[linter]
    if not shutil.which(template[0]):
        return f"{linter} is not installed here; review the content manually instead."
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / filename
        path.write_text(content, encoding="utf-8")
        argv = [a.replace("{file}", str(path)).replace("{dir}", tmp) for a in template]
        code, out = await run_subprocess(argv, timeout=60, cwd=tmp)
    return f"{linter} exit={code}\n{out.replace(tmp, '.') or 'no findings'}"


async def query_prometheus(args: dict[str, Any], ctx: ToolContext) -> str:
    url = ctx.settings.prometheus_url.rstrip("/")
    params = {"query": str(args.get("promql", ""))}
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(f"{url}/api/v1/query", params=params)
    r.raise_for_status()
    data = r.json().get("data", {})
    return truncate(str(data.get("result", data)), 6000)


async def propose_action(args: dict[str, Any], ctx: ToolContext) -> str:
    command = str(args.get("command", "")).strip()
    verdict = classify_command(command)
    if verdict.risk == "blocked":
        return f"BLOCKED by policy ({verdict.reason}). Do not suggest this command; find a safer approach."
    action = await ctx.actions.create(
        ctx.session_id,
        user_id=ctx.user_id,
        command=command,
        reason=str(args.get("reason", "")),
        rollback=str(args.get("rollback", "")),
        risk=verdict.risk,
        risk_reason=verdict.reason,
    )
    extra = (
        " DESTRUCTIVE: requires explicit confirmation and a verified backup."
        if verdict.risk == "destructive"
        else ""
    )
    return (
        f"Action {action['id']} recorded as PENDING human approval (risk={verdict.risk}).{extra} "
        "It has NOT been executed. Tell the user the action id, what it does, and the rollback plan."
    )


# --------------------------------------------------------------------------- registry


def build_tools(settings: Settings) -> list[Tool]:
    """Deterministic, sorted tool list (stable order keeps the prompt cache warm)."""
    tools = [
        Tool(
            ToolSpec(
                "search_knowledge",
                "Search the team's internal runbooks, postmortems and standards. Use this first for "
                "incidents and for questions about how *this* team does things. Cite the source.",
                {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search terms, e.g. 'CrashLoopBackOff OOMKilled'",
                        },
                        "k": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            ),
            search_knowledge,
        ),
        Tool(
            ToolSpec(
                "propose_action",
                "Propose a state-changing command (deploy, restart, scale, rollback, apply). It is NOT "
                "executed: it is queued for a human to approve. Always include the rollback.",
                {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string"},
                        "reason": {"type": "string", "description": "Why this is the right action now"},
                        "rollback": {"type": "string", "description": "Exact command(s) to undo it"},
                    },
                    "required": ["command", "reason", "rollback"],
                    "additionalProperties": False,
                },
            ),
            propose_action,
        ),
    ]
    if settings.tool_linters_enabled:
        tools.append(
            Tool(
                ToolSpec(
                    "run_linter",
                    "Run a static analyser on a file the user shared: hadolint (Dockerfile), shellcheck, "
                    "yamllint, kubeconform (K8s manifests), tflint/checkov (Terraform), "
                    "actionlint (GH Actions).",
                    {
                        "type": "object",
                        "properties": {
                            "linter": {"type": "string", "enum": sorted(_LINTERS)},
                            "content": {"type": "string", "description": "Full file content"},
                        },
                        "required": ["linter", "content"],
                        "additionalProperties": False,
                    },
                ),
                run_linter,
            )
        )
    if settings.prometheus_url:
        tools.append(
            Tool(
                ToolSpec(
                    "query_prometheus",
                    "Run an instant PromQL query against the team's Prometheus.",
                    {
                        "type": "object",
                        "properties": {"promql": {"type": "string"}},
                        "required": ["promql"],
                        "additionalProperties": False,
                    },
                ),
                query_prometheus,
            )
        )
    return sorted(tools, key=lambda t: t.spec.name)


class ToolExecutor:
    def __init__(self, tools: list[Tool]) -> None:
        self.tools = {t.spec.name: t for t in tools}

    @property
    def specs(self) -> list[ToolSpec]:
        return [t.spec for t in self.tools.values()]

    async def execute(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            TOOL_CALLS.labels(call.name, "unknown").inc()
            return ToolResult(call.id, call.name, f"Unknown tool '{call.name}'.", is_error=True)
        if "__invalid_json__" in call.arguments:
            TOOL_CALLS.labels(call.name, "invalid_args").inc()
            return ToolResult(call.id, call.name, "Arguments were not valid JSON; retry.", is_error=True)
        try:
            out = await tool.handler(call.arguments, ctx)
            TOOL_CALLS.labels(call.name, "ok").inc()
            return ToolResult(call.id, call.name, truncate(redact(out)))
        except Exception as e:  # tool failures are fed back to the model, never crash the turn
            TOOL_CALLS.labels(call.name, "error").inc()
            return ToolResult(call.id, call.name, redact(f"{type(e).__name__}: {e}"), is_error=True)
