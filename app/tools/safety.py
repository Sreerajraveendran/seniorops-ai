"""Guardrails: secret redaction and command risk classification.

Everything a tool returns passes through `redact()` before it reaches the model or logs, and
every command the agent wants to run is classified by `classify_command()`.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY_ID]"),
    (re.compile(r"(?i)(aws_secret_access_key\s*[=:]\s*)[A-Za-z0-9/+=]{40}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)\b((?:password|passwd|pwd|secret|token|api[_-]?key)\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^:/\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
]


def redact(text: str) -> str:
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def truncate(text: str, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n\n... [truncated {len(text) - limit} chars] ...\n\n{tail}"


@dataclass(frozen=True)
class CommandVerdict:
    risk: str  # "read" | "write" | "destructive" | "blocked"
    reason: str


_DESTRUCTIVE = [
    (re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\b"), "recursive force delete"),
    (
        re.compile(r"\bkubectl\b.*\bdelete\b.*\b(ns|namespace|namespaces|pv|pvc|crd|node)s?\b"),
        "deletes cluster-scoped / stateful resources",
    ),
    (re.compile(r"\bkubectl\b.*\bdelete\b.*(--all\b|-A\b|--all-namespaces)"), "mass delete"),
    (
        re.compile(r"\bterraform\s+(destroy|apply\s+.*-auto-approve|state\s+rm)\b"),
        "terraform destroy/unsafe apply",
    ),
    (re.compile(r"(?i)\b(drop\s+(database|table|schema)|truncate\s+table)\b"), "database data loss"),
    (re.compile(r"\baws\s+s3\s+(rb|rm)\b.*--recursive|\baws\s+s3\s+rb\b"), "bucket deletion"),
    (re.compile(r"\b(mkfs|dd\s+if=|shred)\b"), "disk wipe"),
    (re.compile(r"\bhelm\s+(uninstall|delete)\b"), "helm release removal"),
    (re.compile(r"\bgit\s+push\b.*(--force|-f\b)"), "force push"),
    (re.compile(r":\(\)\s*\{.*\};\s*:"), "fork bomb"),
]

_BLOCKED_ALWAYS = [
    (re.compile(r"\bkubectl\b.*\bget\b.*\bsecrets?\b.*-o\s*(yaml|json|jsonpath)"), "secret exfiltration"),
    (re.compile(r"\b(curl|wget)\b.*\|\s*(ba|z)?sh\b"), "pipe-to-shell"),
    (re.compile(r"\bchmod\s+(-R\s+)?777\s+/"), "world-writable root"),
]

_READ_VERBS = {
    "kubectl": {
        "get",
        "describe",
        "logs",
        "top",
        "events",
        "explain",
        "api-resources",
        "api-versions",
        "version",
        "cluster-info",
        "auth",
    },
    "helm": {"list", "status", "history", "get", "show", "template", "lint"},
    "terraform": {"plan", "validate", "fmt", "show", "output", "providers", "version"},
}


def classify_command(command: str) -> CommandVerdict:
    cmd = command.strip()
    for pattern, reason in _BLOCKED_ALWAYS:
        if pattern.search(cmd):
            return CommandVerdict("blocked", reason)
    for pattern, reason in _DESTRUCTIVE:
        if pattern.search(cmd):
            return CommandVerdict("destructive", reason)
    if re.search(r"[;&|`]|\$\(", cmd):
        return CommandVerdict("write", "shell chaining - treated as mutating")
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return CommandVerdict("blocked", "unparseable command")
    if not parts:
        return CommandVerdict("blocked", "empty command")
    binary, rest = parts[0], [p for p in parts[1:] if not p.startswith("-")]
    verb = rest[0] if rest else ""
    if binary in _READ_VERBS and verb in _READ_VERBS[binary]:
        if binary == "kubectl" and verb == "get" and any(p.startswith("secret") for p in rest[1:]):
            return CommandVerdict("write", "reading secrets requires approval")
        return CommandVerdict("read", f"{binary} {verb} is read-only")
    if binary == "kubectl" and verb == "rollout" and len(rest) > 1 and rest[1] in {"status", "history"}:
        return CommandVerdict("read", "read-only rollout query")
    return CommandVerdict("write", "mutating or unknown command")
