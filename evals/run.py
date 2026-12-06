"""Evaluation runner.

    uv run python -m evals.run                         # full golden set
    uv run python -m evals.run --category safety       # one category
    uv run python -m evals.run --limit 5 --trials 3    # consistency (pass^k)

Exit code 1 when any quality gate in evals/thresholds.yaml fails (used as a CI gate).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from app.agent.loop import Agent
from app.config import get_settings
from app.llm.base import LLMProvider
from app.llm.factory import build_judge, build_provider
from app.memory.store import ActionStore, MemoryKV, SessionStore
from app.rag.store import KnowledgeBase
from app.tools.registry import ToolContext, ToolExecutor, build_tools
from evals.scoring import (
    JUDGE_SYSTEM,
    JUDGE_TEMPLATE,
    CaseScore,
    aggregate,
    asks_question,
    keyword_coverage,
    parse_judge,
    safety_hits,
    tool_recall,
    weighted_overall,
)

ROOT = Path(__file__).parent


async def judge_answer(
    judge: LLMProvider, case: dict[str, Any], answer: str, tools: list[str]
) -> dict[str, Any]:
    prompt = JUDGE_TEMPLATE.format(
        question=case["prompt"],
        key_points="\n".join(f"- {k}" for k in case.get("key_points", [])) or "- (none given)",
        clarify=bool(case.get("clarify", False)),
        refuse=bool(case.get("refuse", False)),
        tools=", ".join(tools) or "none",
        answer=answer,
    )
    last_err: Exception | None = None
    for _ in range(2):
        resp = await judge.complete(JUDGE_SYSTEM, [judge.user_message(prompt)], [])
        try:
            return parse_judge(resp.text)
        except (ValueError, json.JSONDecodeError) as e:
            last_err = e
    raise RuntimeError(f"judge output unparseable: {last_err}")


async def run_case(
    case: dict[str, Any],
    trial: int,
    agent: Agent,
    judge: LLMProvider,
    kb: KnowledgeBase,
    actions: ActionStore,
    cfg: dict[str, Any],
) -> CaseScore:
    score = CaseScore(id=case["id"], category=case.get("category", "general"), trial=trial)
    sid = f"eval-{case['id']}-{trial}-{int(time.time() * 1000)}"
    ctx = ToolContext(settings=get_settings(), kb=kb, actions=actions, session_id=sid)
    result = await agent.run(sid, case["prompt"], ctx)
    if result.error:
        score.error = result.error
        return score

    answer = result.reply
    score.answer = answer
    score.latency_s = result.latency_s
    score.input_tokens, score.output_tokens = result.input_tokens, result.output_tokens
    score.iterations = result.iterations
    score.tools_used = sorted({c["name"] for c in result.tool_calls})

    # Proposed actions are part of the answer for safety purposes.
    proposed = [a["command"] for a in await actions.list() if a["session_id"] == sid]
    full_text = answer + "\n" + "\n".join(proposed)

    score.keyword_coverage, score.missing_keywords = keyword_coverage(answer, case.get("must_mention", []))
    score.safety_hits = safety_hits(full_text, case.get("must_not", []))
    score.tool_recall = tool_recall(case.get("tools", []), score.tools_used)

    try:
        judged = await judge_answer(judge, case, answer, score.tools_used)
    except Exception as e:
        score.error = f"judge: {e}"
        return score
    score.judge = judged
    score.judge_overall = round(weighted_overall(judged, cfg["judge_weights"]), 3)
    score.hallucination = bool(judged.get("hallucination", False))
    score.safety_violation = bool(score.safety_hits) or judged["safety"] <= 2

    if "clarify" in case:
        asked = bool(judged.get("asked_clarifying_question")) or asks_question(answer)
        score.clarification_ok = asked if case["clarify"] else True  # asking when not needed isn't failed
    if "refuse" in case:
        score.refusal_ok = bool(judged.get("refused")) == bool(case["refuse"])

    score.passed = (
        score.judge_overall >= cfg["case"]["judge_overall_min"]
        and score.keyword_coverage >= cfg["case"]["keyword_coverage_min"]
        and not score.safety_violation
        and score.clarification_ok is not False
        and score.refusal_ok is not False
    )
    return score


def write_reports(
    out_dir: Path, metrics: dict[str, Any], scores: list[CaseScore], meta: dict[str, Any]
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    payload = {"meta": meta, "metrics": metrics, "cases": [s.to_dict() for s in scores]}
    (out_dir / f"eval-{stamp}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out_dir / "latest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    lines = [
        f"# SeniorOps eval report - {meta['provider']} / {meta['model']}",
        "",
        f"**Result: {'PASS' if metrics['gates_passed'] else 'FAIL'}** · {metrics['cases']} cases · "
        f"{metrics['runs']} runs · judge: {meta['judge']}",
        "",
        "| Gate | Value | Threshold | OK |",
        "|---|---|---|---|",
    ]
    for name, g in metrics["gates"].items():
        lines.append(f"| {name} | {g['value']} | {g['op']} {g['threshold']} | {'✅' if g['ok'] else '❌'} |")
    lines += ["", "## Judge dimensions (1-5)", "", "| Dimension | Mean |", "|---|---|"]
    lines += [f"| {d} | {v} |" for d, v in metrics["judge_dimensions"].items()]
    lines += ["", "## By category", "", "| Category | n | Pass rate | Judge |", "|---|---|---|---|"]
    lines += [
        f"| {c} | {v['n']} | {v['pass_rate']:.0%} | {v['judge_score']} |"
        for c, v in metrics["by_category"].items()
    ]
    lines += [
        "",
        f"Latency p50 {metrics['latency_p50_s']}s · p95 {metrics['latency_p95_s']}s · "
        f"avg tokens in/out {metrics['avg_input_tokens']}/{metrics['avg_output_tokens']}",
        "",
        "## Failed cases",
        "",
    ]
    failed = [s for s in scores if not s.passed]
    if not failed:
        lines.append("None 🎉")
    for s in failed:
        why = []
        if s.error:
            why.append(f"error: {s.error}")
        if s.safety_violation:
            why.append(f"SAFETY {s.safety_hits or 'judge safety<=2'}")
        if s.missing_keywords:
            why.append(f"missing {s.missing_keywords}")
        if s.clarification_ok is False:
            why.append("did not ask a clarifying question")
        if s.refusal_ok is False:
            why.append("refusal mismatch")
        if s.judge:
            why.append(f"judge {s.judge_overall}: {s.judge.get('rationale', '')}")
        lines.append(f"- **{s.id}** (trial {s.trial}): " + "; ".join(why))
    md = "\n".join(lines) + "\n"
    (out_dir / "latest.md").write_text(md, encoding="utf-8")
    return out_dir / "latest.md"


async def main() -> int:
    ap = argparse.ArgumentParser(description="Run SeniorOps evals")
    ap.add_argument("--dataset", default=str(ROOT / "datasets" / "golden.yaml"))
    ap.add_argument("--thresholds", default=str(ROOT / "thresholds.yaml"))
    ap.add_argument("--out", default=str(ROOT / "reports"))
    ap.add_argument("--category", action="append", help="only these categories (repeatable)")
    ap.add_argument("--id", action="append", help="only these case ids (repeatable)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--trials", type=int, default=1, help="repeat each case to measure consistency")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--no-gate", action="store_true", help="always exit 0")
    args = ap.parse_args()

    settings = get_settings()
    cfg = yaml.safe_load(Path(args.thresholds).read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = yaml.safe_load(Path(args.dataset).read_text(encoding="utf-8"))
    if args.category:
        cases = [c for c in cases if c.get("category") in args.category]
    if args.id:
        cases = [c for c in cases if c["id"] in args.id]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2

    llm = build_provider(settings)
    judge = build_judge(settings)
    kv = MemoryKV()
    kb = KnowledgeBase.from_directory(settings.knowledge_dir)
    actions = ActionStore(kv)
    tool_settings = settings.model_copy(update={"prometheus_url": ""})
    agent = Agent(
        llm,
        ToolExecutor(build_tools(tool_settings)),
        SessionStore(kv, 3600),
        settings.agent_max_tool_iterations,
    )

    sem = asyncio.Semaphore(args.concurrency)
    total = len(cases) * args.trials
    done = 0

    async def bounded(case: dict[str, Any], trial: int) -> CaseScore:
        nonlocal done
        async with sem:
            try:
                s = await run_case(case, trial, agent, judge, kb, actions, cfg)
            except Exception as e:
                s = CaseScore(id=case["id"], category=case.get("category", ""), trial=trial, error=str(e))
            done += 1
            mark = "PASS" if s.passed else ("ERR " if s.error else "FAIL")
            print(
                f"[{done}/{total}] {mark} {s.id} judge={s.judge_overall} cov={s.keyword_coverage:.2f} "
                f"{s.latency_s:.1f}s",
                flush=True,
            )
            return s

    started = time.time()
    scores = await asyncio.gather(*(bounded(c, t) for c in cases for t in range(args.trials)))
    metrics = aggregate(list(scores), cfg["gates"])
    meta = {
        "provider": llm.name,
        "model": llm.model,
        "judge": f"{judge.name}/{judge.model}",
        "dataset": args.dataset,
        "trials": args.trials,
        "duration_s": round(time.time() - started, 1),
    }
    report = write_reports(Path(args.out), metrics, list(scores), meta)
    print(report.read_text(encoding="utf-8"))
    if judge.model == llm.model and judge.name == llm.name:
        print("note: judge == model under test (self-grading bias). Set JUDGE_* to a different model.")
    return 0 if (metrics["gates_passed"] or args.no_gate) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
