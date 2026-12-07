from app.agent.loop import Agent
from tests.conftest import FakeLLM, call


def _agent(api, script):
    llm = FakeLLM(script)
    api.s.agent = Agent(llm, api.s.executor, api.s.sessions)
    return llm


def test_health_and_not_ready_without_llm(signed_in):
    api = signed_in
    api.s.agent = None
    api.s.llm_error = "No LLM configured"
    assert api.c.get("/healthz").json() == {"status": "ok"}
    r = api.c.get("/readyz")
    assert r.status_code == 503 and r.json()["database"] == "ok"
    assert api.c.post("/v1/chat", json={"message": "hi"}).status_code == 503


def test_chat_persists_and_metrics(signed_in):
    api = signed_in
    _agent(api, ["hello from fake"])
    assert api.c.get("/readyz").status_code == 200
    r = api.c.post("/v1/chat", json={"message": "hi there\nsecond line"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "hello from fake" and body["conversation_id"]

    convs = api.c.get("/v1/conversations").json()
    assert len(convs) == 1 and convs[0]["title"] == "hi there"
    msgs = api.c.get(f"/v1/conversations/{body['conversation_id']}").json()["messages"]
    assert [(m["role"], m["content"]) for m in msgs] == [
        ("user", "hi there\nsecond line"),
        ("assistant", "hello from fake"),
    ]
    assert "seniorops_agent_turns_total" in api.c.get("/metrics").text


def test_stream_persists(signed_in):
    api = signed_in
    _agent(api, [[call("search_knowledge", query="oom")], "final"])
    r = api.c.post("/v1/chat/stream", json={"message": "oom?"})
    assert r.status_code == 200
    text = r.text
    assert "event: session" in text and "conversation_id" in text
    assert "event: tool_call" in text and "event: message" in text and "event: done" in text
    conv_id = api.c.get("/v1/conversations").json()[0]["id"]
    msgs = api.c.get(f"/v1/conversations/{conv_id}").json()["messages"]
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["content"] == "final"
    assert msgs[-1]["tool_calls"][0]["name"] == "search_knowledge"


def test_history_rebuilt_from_postgres_after_cache_loss(signed_in):
    api = signed_in
    llm = _agent(api, ["first answer", "second answer"])
    conv_id = api.c.post("/v1/chat", json={"message": "first question"}).json()["conversation_id"]

    # Simulate Redis losing the cached native history.
    api.run(api.s.sessions.delete, conv_id)
    api.c.post("/v1/chat", json={"message": "second question", "conversation_id": conv_id})

    second_call = llm.calls[1]
    assert [m["content"] for m in second_call] == ["first question", "first answer", "second question"]


def test_requires_login(api):
    _agent(api, ["x"])
    assert api.c.post("/v1/chat", json={"message": "hi"}).status_code == 401
    assert api.c.get("/v1/conversations").status_code == 401
    api.c.cookies.set("seniorops_session", "forged.token.value")
    assert api.c.get("/v1/auth/me").status_code == 401


def test_bearer_token_also_works(api):
    from app.auth import issue_session_token

    user = api.make_user("bearer@example.com")
    token = issue_session_token(api.s.settings, user)
    r = api.c.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["email"] == "bearer@example.com"


def test_invalid_conversation_id(signed_in):
    api = signed_in
    _agent(api, ["x"])
    assert api.c.post("/v1/chat", json={"message": "x", "conversation_id": "../etc"}).status_code == 422


def test_daily_quota(signed_in):
    api = signed_in
    api.s.settings = api.s.settings.model_copy(update={"daily_message_limit": 2})
    _agent(api, ["a", "b", "c"])
    assert api.c.post("/v1/chat", json={"message": "1"}).status_code == 200
    assert api.c.post("/v1/chat", json={"message": "2"}).status_code == 200
    r = api.c.post("/v1/chat", json={"message": "3"})
    assert r.status_code == 429 and "daily limit" in r.json()["detail"]


def test_rate_limit(signed_in):
    api = signed_in
    api.s.settings = api.s.settings.model_copy(update={"rate_limit_per_minute": 2})
    assert api.c.get("/v1/actions").status_code == 200
    assert api.c.get("/v1/actions").status_code == 200
    assert api.c.get("/v1/actions").status_code == 429


def _propose_destructive(api):
    _agent(
        api,
        [
            [
                call(
                    "propose_action",
                    command="kubectl delete namespace staging",
                    reason="r",
                    rollback="restore",
                )
            ],
            "queued",
        ],
    )
    return api.c.post("/v1/chat", json={"message": "clean staging"}).json()["pending_actions"][0]


def test_action_approval_flow(signed_in):
    api = signed_in
    action = _propose_destructive(api)
    assert action["risk"] == "destructive" and action["user_id"] == str(api.user.id)
    assert api.c.post(f"/v1/actions/{action['id']}/approve", json={}).status_code == 412
    r = api.c.post(f"/v1/actions/{action['id']}/approve", json={"confirm": action["id"]})
    assert r.status_code == 200
    assert r.json()["status"] == "approved"  # execution disabled by default -> not run
    assert api.c.post(f"/v1/actions/{action['id']}/reject").status_code == 409


def test_actions_are_private_and_execution_is_admin_only(signed_in):
    api = signed_in
    api.s.settings = api.s.settings.model_copy(update={"actions_execution_enabled": True})
    _agent(api, [[call("propose_action", command="echo hello", reason="r", rollback="none")], "ok"])
    action = api.c.post("/v1/chat", json={"message": "say hi"}).json()["pending_actions"][0]

    other = api.make_user("b@example.com")
    api.login_as(other)
    assert api.c.get("/v1/actions").json() == []
    assert api.c.post(f"/v1/actions/{action['id']}/approve", json={}).status_code == 404

    api.login_as(api.user)  # owner, but not admin: approved without executing
    r = api.c.post(f"/v1/actions/{action['id']}/approve", json={}).json()
    assert r["status"] == "approved" and "Only admins" in r["note"]


def test_conversation_rename_delete_and_isolation(signed_in):
    api = signed_in
    _agent(api, ["x"])
    conv_id = api.c.post("/v1/chat", json={"message": "mine"}).json()["conversation_id"]
    assert api.c.patch(f"/v1/conversations/{conv_id}", json={"title": "Renamed"}).json()["title"] == "Renamed"

    api.login_as(api.make_user("b@example.com"))
    assert api.c.get(f"/v1/conversations/{conv_id}").status_code == 404
    assert api.c.delete(f"/v1/conversations/{conv_id}").status_code == 404
    assert api.c.post("/v1/chat", json={"message": "hijack", "conversation_id": conv_id}).status_code == 404
    assert api.c.get("/v1/conversations").json() == []

    api.login_as(api.user)
    assert api.c.delete(f"/v1/conversations/{conv_id}").json() == {"status": "deleted"}
    assert api.c.get(f"/v1/conversations/{conv_id}").status_code == 404


def test_ui_served_locally_and_can_be_turned_off(api):
    r = api.c.get("/")
    assert r.status_code == 200 and "SeniorOps AI" in r.text and 'id="paused"' in r.text
    # On AWS, CloudFront serves the page from S3
    api.s.settings = api.s.settings.model_copy(update={"serve_ui": False})
    assert api.c.get("/").status_code == 404
    assert api.c.get("/healthz").status_code == 200  # API routes unaffected
