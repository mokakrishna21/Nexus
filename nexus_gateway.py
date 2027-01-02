"""Single-process, local FastAPI gateway for the deterministic Nexus preview."""

import hmac
import json
import re
from dataclasses import asdict, dataclass, field
from itertools import takewhile
from secrets import token_bytes
from threading import Lock
from time import monotonic, time
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from nexus_session import CANDIDATES, Session, route

app = FastAPI(title="Nexus mock gateway", version="0.3.0-dev")
OUTPUT_RESERVE = 64
SESSION_TTL = 900
MAX_SESSIONS = 512
ID_PATTERN = re.compile(r"[a-zA-Z0-9_.:-]{1,96}")
_KEY = token_bytes(32)


@dataclass
class Entry:
    state: Session
    expires_at: int
    replies: dict[str, tuple[bytes, dict]] = field(default_factory=dict)


_sessions: dict[str, Entry] = {}
_lock = Lock()


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "developer", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Literal["nexus-auto", "mock-cheap", "mock-balanced"]
    messages: list[Message] = Field(min_length=1)
    stream: StrictBool = False


def request_error(code: str, message: str, param: str | None = None, status: int = 400):
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "code": code,
                "param": param,
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, _exception: RequestValidationError) -> JSONResponse:
    return request_error(
        "invalid_request",
        "Provide a supported alias, nonempty text messages, and an optional boolean stream field.",
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "mock"}


@app.get("/v1/models")
def models():
    aliases = ["nexus-auto", *(candidate.alias for candidate in CANDIDATES)]
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": 0, "owned_by": "nexus"} for alias in aliases
        ],
    }


def _digest(value: object) -> bytes:
    return hmac.digest(_KEY, json.dumps(value, separators=(",", ":")).encode(), "sha256")


def _completion(model: str, prompt_units: int, routing: dict) -> dict:
    content = f"Nexus mock completion from {model}."
    completion_units = len(content.encode("utf-8"))
    return {
        "id": f"chatcmpl-{uuid4().hex}",
        "object": "chat.completion",
        "created": int(time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_units,
            "completion_tokens": completion_units,
            "total_tokens": prompt_units + completion_units,
        },
        "nexus": routing,
    }


@app.post("/v1/routing/predict")
@app.post("/v1/chat/completions")
def chat_completion(
    http: Request,
    request: ChatRequest,
    x_nexus_session_id: str | None = Header(None),
    x_nexus_request_id: str | None = Header(None),
    x_nexus_policy: Literal["s1", "r1", "r0"] | None = Header(None),
):
    preview = http.scope["route"].path == "/v1/routing/predict"
    for header in ("x-nexus-session-id", "x-nexus-request-id", "x-nexus-policy"):
        if len(http.headers.getlist(header)) > 1:
            return request_error("duplicate_header", "Pass each Nexus header only once.", header)
    if request.stream:
        return request_error(
            "unsupported_streaming", "Only non-streaming requests are supported.", "stream"
        )
    sid, rid = x_nexus_session_id, x_nexus_request_id
    for name, value in (("x-nexus-session-id", sid), ("x-nexus-request-id", rid)):
        if value is not None and not ID_PATTERN.fullmatch(value):
            return request_error("invalid_id", "Use 1–96 letters, digits or . _ : -", name)
    if request.model != "nexus-auto" and x_nexus_policy:
        return request_error("policy_conflict", "Use routing policies with nexus-auto only.")
    policy = (
        request.model
        if request.model != "nexus-auto"
        else x_nexus_policy or ("s1" if sid else "r1")
    )
    prompt_units = sum(
        len(m.content.encode("utf-8", errors="replace")) + 1 for m in request.messages
    )
    prefix = [
        (m.role, m.content)
        for m in takewhile(lambda m: m.role in ("system", "developer"), request.messages)
    ]
    prefix_id = _digest(prefix).hex() if sid and prefix else None
    fingerprint = _digest(request.model_dump()) if sid and rid and not preview else None

    # Serialize lookup, simulated dispatch and commit. No external I/O while locked.
    with _lock:
        now = int(monotonic())
        entry = _sessions.get(sid) if sid else None
        if entry and entry.expires_at <= now:
            entry = None
        if entry and policy != entry.state.policy:
            return request_error(
                "policy_conflict", "Use a new session to change policy or model.", status=409
            )
        if entry and fingerprint and rid in entry.replies:
            original, reply = entry.replies[rid]
            if original != fingerprint:
                return request_error(
                    "request_conflict", "Request ID already used with different input.", status=409
                )
            return reply

        state = entry.state if entry else Session(policy)
        step = route(
            state,
            session_id=sid or "ephemeral",
            context_units=prompt_units + OUTPUT_RESERVE,
            prefix_id=prefix_id,
            now=now,
        )
        decision = step.decision
        if decision.model is None:
            reasons = step.rejected_by.get(state.pin, []) if state.pin else []
            if "budget" in reasons or all("budget" in r for r in step.rejected_by.values()):
                return request_error(
                    "budget_exhausted", "Remaining mock budget cannot cover the cold cost."
                )
            return request_error(
                decision.reason, "No eligible mock model fits this request.", "messages"
            )
        details = {"policy": policy, **asdict(decision), "remaining_before_micros": state.remaining}
        if preview:
            return {**details, "rejected_by": step.rejected_by}
        if sid and not entry:
            for key in [key for key, item in _sessions.items() if item.expires_at <= now]:
                del _sessions[key]
            if len(_sessions) >= MAX_SESSIONS:
                return request_error(
                    "session_capacity", "All local session slots are in use.", status=503
                )
        details.update(
            charged_micros=step.charged_micros, remaining_after_micros=step.after.remaining
        )
        reply = _completion(decision.model, prompt_units, details)
        if sid:
            replies = entry.replies if entry else {}
            if rid and fingerprint:
                replies[rid] = (fingerprint, reply)
            _sessions[sid] = Entry(step.after, now + SESSION_TTL, replies)
        return reply
