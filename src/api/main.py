"""HTTP API: the trust boundary. The browser never talks to the model.

    POST /ask          {question, faults?} + X-Customer-Id  -> validated response + trace summary
    POST /ask/stream   same body, Server-Sent Events: progress events, then ONE final event
    GET  /customers    synthetic customer ids for the demo "signed in as" picker
    GET  /traces/{id}  full trace (spans), only for the customer it belongs to
    GET  /health
    POST /login, GET /auth/check, POST /logout   panel login for the hosted demo (api/auth.py)

X-Customer-Id stands in for an authenticated session: in production it would come from
the auth layer, never from the client. The agent takes customer_id only from here.

Streaming sends progress, not tokens: customer text is released only after validation.
Fault switches are accepted only when DEMO_MODE=true.

Run:  uvicorn api.main:app --app-dir src --port 8000
"""

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent import config
from agent.graph import Agent, Faults, get_agent
from agent.tracing import build_trace, get_trace, write_trace
from api import auth


class FaultsIn(BaseModel):
    tool_timeout: Literal["always", "never", "random"] | None = None
    model_down: Literal["primary", "all"] | None = None
    bad_answer: bool = False


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    faults: FaultsIn | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the corpus, embeddings and model client before the first request, not during it.
    await asyncio.to_thread(get_agent)
    yield


app = FastAPI(title="Grounded card-servicing agent", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["*"],
                   allow_headers=["*"])
app.include_router(auth.router)

_ACCOUNTS = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))


def agent_dep() -> Agent:
    return get_agent()


def _faults(body: AskIn) -> Faults:
    if body.faults is None:
        return Faults()
    if not config.DEMO_MODE:
        raise HTTPException(403, "fault injection is only available when DEMO_MODE=true")
    return Faults(**body.faults.model_dump())


def _customer(x_customer_id: str | None) -> str:
    if not x_customer_id:
        raise HTTPException(401, "missing X-Customer-Id (stands in for an authenticated session)")
    return x_customer_id


def _trace_summary(trace: dict) -> dict:
    keys = ("trace_id", "decision", "model_used", "degraded", "fallback_reason", "injection_suspected",
            "validation_errors", "repairs", "tickets", "cited_docs", "total_ms", "llm_calls", "tokens",
            "cost_usd", "prompt_version", "provider")
    return {k: trace[k] for k in keys}


def _result_payload(run) -> dict:
    trace = build_trace(run)
    write_trace(trace)
    return {"response": run.response.model_dump(), "trace": _trace_summary(trace)}


@app.post("/ask")
async def ask(body: AskIn, x_customer_id: str | None = Header(None), agent: Agent = Depends(agent_dep)):
    customer_id, faults = _customer(x_customer_id), _faults(body)
    run = await agent.run(customer_id, body.question, faults)
    return _result_payload(run)


@app.post("/ask/stream")
async def ask_stream(body: AskIn, x_customer_id: str | None = Header(None), agent: Agent = Depends(agent_dep)):
    customer_id, faults = _customer(x_customer_id), _faults(body)

    async def events():
        try:
            async for kind, payload in agent.stream(customer_id, body.question, faults):
                if kind == "progress":
                    yield _sse("progress", {"step": payload})
                else:
                    yield _sse("final", _result_payload(payload))
        except Exception as exc:  # never leave the client hanging without a final event
            yield _sse("error", {"message": "Something went wrong on our side. Nothing on your account has changed.",
                                 "detail": type(exc).__name__})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@app.get("/customers")
async def customers():
    return [{"customer_id": cid, "name": r["name"], "card_product": r["card_product"]} for cid, r in _ACCOUNTS.items()]


@app.get("/traces/{trace_id}")
async def trace(trace_id: str, x_customer_id: str | None = Header(None)):
    record = get_trace(trace_id)
    if record is None or record["customer_id"] != _customer(x_customer_id):
        raise HTTPException(404, "trace not found")
    return record


@app.get("/health")
async def health():
    return {"status": "ok", "provider": config.LLM_PROVIDER, "models": config.MODELS[config.LLM_PROVIDER],
            "prompt_version": config.PROMPT_VERSION, "demo_mode": config.DEMO_MODE}
