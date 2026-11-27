import json
import threading

import httpx
import pytest
import sqlalchemy as sa
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hg import ops
from hg.summary_engine import Evidence, decode_topics, generate


class Handler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Handler.requests.append(body)
        rows = json.loads(body["messages"][-1]["content"])
        topics = [{"theme": "；".join(row["text"][:12] for row in rows[:2]),
                   "evidence": [rows[0]["id"]]}]
        payload = json.dumps({"choices": [{"message": {"content": json.dumps({"topics": topics}, ensure_ascii=False)}}]}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def config(base, limit=500):
    return {"base_url": base, "api_key": "test", "model": "mock", "timeout": 5,
            "max_chars": limit, "skill_text": "总结输入并引用证据。", "skill_hash": "a" * 64}


def test_generate_single_preserves_source_ids():
    Handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = serve(server)
    try:
        rows = [{"text": "整理周会纪要", "count": 2}, {"text": "核对负责人名单", "count": 1}]
        result = ops.ask_model(rows, config=config(f"http://127.0.0.1:{server.server_port}/v1"))
        assert result[0]["evidence"] == ["E1"]
        assert len(Handler.requests) == 1
        assert Handler.requests[0]["messages"][0]["content"].startswith("总结输入")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_generate_hierarchical_compression_and_full_tail():
    Handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = serve(server)
    try:
        rows = [{"text": "前缀内容。" * 180 + "关键尾部任务：核对跨日费用。", "count": 1},
                {"text": "安排下一步测试和复核。" * 80, "count": 1}]
        result = generate(rows, config(f"http://127.0.0.1:{server.server_port}/v1", 260), "", clean=ops.redact)
        assert result and all(ref.startswith("E") for ref in result[0]["evidence"])
        assert len(Handler.requests) > 2
        user_payloads = [json.loads(r["messages"][-1]["content"]) for r in Handler.requests]
        first_pass = [row for payload in user_payloads for row in payload if row["id"] == "E1"]
        assert "".join(row["text"] for row in first_pass) == rows[0]["text"]
        assert all(len(r["messages"][-1]["content"]) <= 260 for r in Handler.requests)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_fingerprint_reads_skill_and_runtime(monkeypatch, tmp_path):
    from hg import llm_settings
    from hg.db import metadata

    test_engine = sa.create_engine("sqlite:///" + str(tmp_path / "x.db"))
    monkeypatch.setattr(ops, "engine", test_engine)
    try:
        metadata.create_all(test_engine)
        original = ops.skill_fingerprint()
        with test_engine.begin() as conn:
            conn.execute(ops.settings_table.insert().values(id=llm_settings.PROMPT,
                                                          value={"text": "变更的总结说明"}))
            changed = ops.skill_fingerprint(conn)
        assert len(changed) == 64 and original != changed
        assert ops.skill_fingerprint() == changed
    finally:
        test_engine.dispose()


def test_reduction_checks_local_citations_and_maps_them_to_originals():
    items = [Evidence({"id":"S1"}, ("E2", "E7")),
             Evidence({"id":"S2"}, ("E7", "E9"))]
    def response(refs):
        content = json.dumps({"topics":[{"theme":"归并后的同类事项", "evidence":refs}]})
        return httpx.Response(200, json={"choices":[{"message":{"content":content}}]})

    assert decode_topics(response(["S2","S1"]), items)[0]["evidence"] == ["E7","E9","E2"]
    with pytest.raises(ValueError, match="证据"):
        decode_topics(response(["E1"]), items)
