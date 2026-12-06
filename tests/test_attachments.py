from app.agent.loop import Agent
from app.files import compose_user_turn, safe_filename, sniff
from tests.conftest import FakeLLM

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def make_pdf(text: str) -> bytes:
    """A minimal valid one-page PDF containing `text` (no PDF library needed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def upload(api, name, data, ctype="application/octet-stream"):
    return api.c.post("/v1/attachments", files={"file": (name, data, ctype)})


def test_sniff_and_filename():
    assert sniff(b"%PDF-1.7 ...") == ("pdf", "application/pdf")
    assert sniff(PNG) == ("image", "image/png")
    assert sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == ("image", "image/webp")
    assert sniff(b"MZ\x90\x00 an exe") is None
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\Users\\me\\report (final).pdf") == "report (final).pdf"


def test_pdf_upload_text_reaches_the_llm(signed_in):
    api = signed_in
    r = upload(api, "runbook.pdf", make_pdf("Restart the payments service with care"))
    assert r.status_code == 201
    att = r.json()
    assert att["kind"] == "pdf" and att["pages"] == 1

    llm = FakeLLM(["read it"])
    api.s.agent = Agent(llm, api.s.executor, api.s.sessions)
    body = api.c.post("/v1/chat", json={"message": "summarize", "attachment_ids": [att["id"]]}).json()
    sent = llm.calls[0][-1]["content"]
    assert '<document name="runbook.pdf">' in sent and "payments service" in sent
    assert sent.endswith("summarize")

    msgs = api.c.get(f"/v1/conversations/{body['conversation_id']}").json()["messages"]
    assert msgs[0]["content"] == "summarize"  # DB keeps what the user typed
    assert msgs[0]["attachments"][0]["filename"] == "runbook.pdf"

    # Re-sending an already-linked attachment is refused.
    again = api.c.post("/v1/chat", json={"message": "again", "attachment_ids": [att["id"]]})
    assert again.status_code == 400


def test_image_is_stored_and_served_not_read(signed_in):
    api = signed_in
    att = upload(api, "diagram.png", PNG).json()
    assert att["kind"] == "image" and att["content_type"] == "image/png"
    r = api.c.get(att["url"])
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["content-type"] == "image/png" and r.headers["content-disposition"].startswith("inline")
    text = compose_user_turn("what is this?", [type("A", (), {**att, "extracted_text": ""})()], 1000)
    assert "not visible to you" in text


def test_rejects_spoofed_type_and_oversize(signed_in):
    api = signed_in
    assert upload(api, "evil.pdf", b"MZ\x90\x00 not a pdf", "application/pdf").status_code == 415
    api.s.settings = api.s.settings.model_copy(update={"max_upload_mb": 1})
    big = b"%PDF-1.4\n" + b"0" * (1024 * 1024 + 10)
    assert upload(api, "big.pdf", big).status_code == 413


def test_storage_quota(signed_in):
    api = signed_in
    api.s.settings = api.s.settings.model_copy(update={"user_storage_limit_mb": 0})
    assert upload(api, "a.png", PNG).status_code == 413


def test_attachments_are_private(signed_in):
    api = signed_in
    att = upload(api, "secret.png", PNG).json()
    api.login_as(api.make_user("b@example.com"))
    assert api.c.get(att["url"]).status_code == 404
    assert api.c.delete(f"/v1/attachments/{att['id']}").status_code == 404
    api.s.agent = Agent(FakeLLM(["x"]), api.s.executor, api.s.sessions)
    r = api.c.post("/v1/chat", json={"message": "steal", "attachment_ids": [att["id"]]})
    assert r.status_code == 400


def test_remove_unsent_and_delete_conversation_cleans_s3(signed_in):
    api = signed_in
    unsent = upload(api, "drop.png", PNG).json()
    assert api.c.delete(f"/v1/attachments/{unsent['id']}").json() == {"status": "deleted"}
    assert len(api.s.blobs.objects) == 0

    att = upload(api, "keep.png", PNG).json()
    api.s.agent = Agent(FakeLLM(["ok"]), api.s.executor, api.s.sessions)
    conv_id = api.c.post("/v1/chat", json={"message": "look", "attachment_ids": [att["id"]]}).json()[
        "conversation_id"
    ]
    assert len(api.s.blobs.objects) == 1
    api.c.delete(f"/v1/conversations/{conv_id}")
    api.c.get("/healthz")  # let the background cleanup task run
    assert len(api.s.blobs.objects) == 0
    assert api.c.get(att["url"]).status_code == 404


def test_uploads_disabled_without_bucket(signed_in):
    api = signed_in
    api.s.blobs = None
    assert upload(api, "a.png", PNG).status_code == 503
