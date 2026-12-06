from app.config import Settings
from app.llm.base import LLMError
from app.llm.factory import build_provider
from app.rag.store import KnowledgeBase, tokenize


def test_kb_loads_and_ranks(kb):
    assert len(kb.chunks) > 10
    top = kb.search("pod OOMKilled exit code 137", k=1)[0][0]
    assert top.source == "kubernetes-pod-failures.md"
    assert kb.search("terraform state lock force-unlock", k=1)[0][0].source == "terraform-standards.md"


def test_kb_empty():
    kb = KnowledgeBase()
    kb.build()
    assert kb.search("anything") == []


def test_tokenize_keeps_devops_terms():
    assert "force-unlock" in tokenize("Run terraform force-unlock now")


def _s(**kw):
    return Settings(_env_file=None, **kw)


def test_provider_autodetect():
    assert _s(anthropic_api_key="x").resolve_provider() == "anthropic"
    assert _s(openai_api_key="x").resolve_provider() == "openai"
    assert _s(llm_api_key="sk-ant-abc").resolve_provider() == "anthropic"
    assert _s(llm_api_key="AIzaXYZ").resolve_provider() == "gemini"
    assert _s(llm_api_key="gsk_abc").resolve_provider() == "groq"
    assert _s(llm_provider="Ollama").resolve_provider() == "ollama"
    assert _s().resolve_provider() == ""


def test_model_defaults():
    s = _s(anthropic_api_key="x")
    assert s.resolve_model("anthropic") == "claude-opus-5-5"
    assert _s(llm_model="custom").resolve_model("openai") == "custom"
    assert "11434" in _s().resolve_base_url("ollama")


def test_build_provider_errors():
    import pytest

    with pytest.raises(LLMError, match="No LLM configured"):
        build_provider(_s())
    with pytest.raises(LLMError, match="Unknown"):
        build_provider(_s(llm_provider="nope"))


def test_build_providers():
    a = build_provider(_s(anthropic_api_key="sk-ant-test"))
    assert a.name == "anthropic" and a.model == "claude-opus-5-5"
    o = build_provider(_s(llm_provider="ollama"))
    assert o.name == "ollama" and o.model == "llama3.1"
