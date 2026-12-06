"""Token streaming: provider stream parsing, agent delta events, and the SSE endpoint."""

import json
from types import SimpleNamespace as NS

import pytest

from app.agent.loop import Agent
from app.llm.base import LLMError
from app.llm.openai_provider import OpenAICompatibleProvider
from tests.conftest import FakeLLM, call


def _chunk(content=None, tool_calls=None, finish=None, usage=None):
    choices = (
        []
        if content is None and tool_calls is None and finish is None
        else [NS(delta=NS(content=content, tool_calls=tool_calls), finish_reason=finish)]
    )
    return NS(model="m-1", choices=choices, usage=usage, model_extra={})


def _tc(index, id=None, name=None, args=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=args))


class _FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self.chunks:
            yield c


def _provider(chunks, name="groq"):
    p = OpenAICompatibleProvider(name, "k", "m-1", "http://x", 100, 5)
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        return _FakeStream(chunks)

    p.client = NS(chat=NS(completions=NS(create=create)))
    return p, captured


async def test_openai_stream_text_and_usage():
    p, kwargs = _provider(
        [
            _chunk("Hel"),
            _chunk("lo"),
            _chunk(finish="stop"),
            _chunk(usage=NS(prompt_tokens=12, completion_tokens=3, prompt_tokens_details=None)),
        ]
    )
    seen = []

    async def on_text(t):
        seen.append(t)

    r = await p.complete("sys", [{"role": "user", "content": "hi"}], [], on_text=on_text)
    assert seen == ["Hel", "lo"] and r.text == "Hello" and r.stop_reason == "end"
    assert (r.input_tokens, r.output_tokens) == (12, 3)
    assert kwargs["stream"] is True and kwargs["stream_options"] == {"include_usage": True}


async def test_openai_stream_reassembles_fragmented_tool_calls():
    p, _ = _provider(
        [
            _chunk(tool_calls=[_tc(0, id="c1", name="search_", args='{"que')]),
            _chunk(tool_calls=[_tc(0, name="knowledge", args='ry": "oom"}')]),
            _chunk(tool_calls=[_tc(1, id="c2", name="run_linter", args="{}")]),
            _chunk(finish="tool_calls"),
        ]
    )
    r = await p.complete("sys", [], [])
    assert [(c.id, c.name, c.arguments) for c in r.tool_calls] == [
        ("c1", "search_knowledge", {"query": "oom"}),
        ("c2", "run_linter", {}),
    ]
    assert r.stop_reason == "tool_use"
    assert r.assistant_message["tool_calls"][0]["function"]["arguments"] == '{"query": "oom"}'


async def test_agent_emits_deltas_then_message(executor, stores, ctx):
    sessions, _, _ = stores
    agent = Agent(FakeLLM(["Roll back the deploy first."]), executor, sessions)
    events = [e async for e in agent.stream("s1", "help", ctx)]
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) > 1 and "".join(deltas) == "Roll back the deploy first."
    assert [e["type"] for e in events][-2:] == ["message", "done"]


async def test_agent_stream_error_is_reported(executor, stores, ctx):
    class Boom(FakeLLM):
        async def complete(self, *a, **k):
            raise LLMError("LLM rate limit reached")

    sessions, _, _ = stores
    events = [e async for e in Agent(Boom([]), executor, sessions).stream("s1", "x", ctx)]
    assert events[-2] == {"type": "error", "message": "LLM rate limit reached"}


def test_sse_endpoint_streams_deltas(signed_in):
    api = signed_in
    api.s.agent = Agent(
        FakeLLM([[call("search_knowledge", query="oom")], "Check memory limits now."]),
        api.s.executor,
        api.s.sessions,
    )
    text = api.c.post("/v1/chat/stream", json={"message": "oom?"}).text
    events = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
    deltas = "".join(e["text"] for e in events if e.get("type") == "delta")
    assert deltas == "Check memory limits now."
    types = [e.get("type") for e in events]
    assert types.index("tool_call") < types.index("delta") < types.index("message")


@pytest.mark.parametrize("name", ["gemini", "ollama"])
async def test_no_stream_options_for_unknown_providers(name):
    p, kwargs = _provider([_chunk("x"), _chunk(finish="stop")], name=name)
    await p.complete("s", [], [])
    assert "stream_options" not in kwargs
