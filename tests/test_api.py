"""API, offline: the real app with the agent swapped for one driven by a fake LLM."""

import asyncio
import json
import time

import httpx
import pytest
from test_graph import EV001, FX_ANSWER, RETRIEVER, FakeLLM, final

from agent import config
from agent.graph import Agent
from api import main


def client_for(*script):
    agent = Agent(llm=FakeLLM(*script), retriever=RETRIEVER)
    main.app.dependency_overrides[main.agent_dep] = lambda: agent
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(config, "TOOL_FAILURE_MODE", "never")
    yield
    main.app.dependency_overrides.clear()


async def test_ask_returns_validated_response_and_trace_summary():
    async with client_for(final(EV001)) as c:
        r = await c.post("/ask", json={"question": "Was my annual fee waived?"}, headers={"X-Customer-Id": "CUST-2000"})
    body = r.json()
    assert r.status_code == 200 and body["response"]["decision"] == "answer"
    assert body["trace"]["llm_calls"] == 1 and "cost_usd" in body["trace"]


async def test_missing_session_is_rejected():
    async with client_for() as c:
        r = await c.post("/ask", json={"question": "hi"})
    assert r.status_code == 401


async def test_faults_rejected_outside_demo_mode(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", False)
    async with client_for() as c:
        r = await c.post("/ask", json={"question": "hi", "faults": {"model_down": "all"}},
                         headers={"X-Customer-Id": "CUST-2000"})
    assert r.status_code == 403


async def test_faults_work_in_demo_mode(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    async with client_for() as c:
        r = await c.post("/ask", json={"question": "hi", "faults": {"model_down": "all"}},
                         headers={"X-Customer-Id": "CUST-2000"})
    assert r.json()["response"]["model_used"] == "none"
    assert r.json()["trace"]["fallback_reason"] == "llm_unavailable"


async def test_stream_sends_progress_then_one_final_event():
    async with client_for(final(FX_ANSWER)) as c:
        r = await c.post("/ask/stream", json={"question": "What is the FX markup?"},
                         headers={"X-Customer-Id": "CUST-2007"})
    events = [block.split("\n") for block in r.text.strip().split("\n\n")]
    names = [e[0].removeprefix("event: ") for e in events]
    assert names[-1] == "final" and names.count("final") == 1 and "progress" in names
    final_data = json.loads(events[-1][1].removeprefix("data: "))
    assert final_data["response"]["message"] == FX_ANSWER["message"]


async def test_trace_is_only_visible_to_its_customer():
    async with client_for(final(FX_ANSWER)) as c:
        r = await c.post("/ask", json={"question": "FX markup?"}, headers={"X-Customer-Id": "CUST-2007"})
        trace_id = r.json()["trace"]["trace_id"]
        mine = await c.get(f"/traces/{trace_id}", headers={"X-Customer-Id": "CUST-2007"})
        theirs = await c.get(f"/traces/{trace_id}", headers={"X-Customer-Id": "CUST-2000"})
    assert mine.status_code == 200 and mine.json()["spans"]
    assert theirs.status_code == 404


async def test_concurrent_requests_overlap():
    async with client_for(*[final(FX_ANSWER) for _ in range(6)]) as c:
        started = time.perf_counter()
        rs = await asyncio.gather(*(c.post("/ask", json={"question": "FX markup?"},
                                           headers={"X-Customer-Id": "CUST-2007"}) for _ in range(6)))
        elapsed = time.perf_counter() - started
    assert all(r.status_code == 200 for r in rs)
    assert elapsed < 6 * config.TOOL_LATENCY_S  # 6 sequential account calls alone would take 2.4 s


async def test_customers_list():
    async with client_for() as c:
        r = await c.get("/customers")
    assert len(r.json()) == 10 and {"customer_id", "name", "card_product"} <= r.json()[0].keys()
