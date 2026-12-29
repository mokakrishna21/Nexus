"""Local FastAPI gateway for the deterministic Nexus preview."""

from time import time
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from nexus_router import Candidate, Request as RoutingRequest, choose_model


app = FastAPI(title="Nexus mock gateway", version="0.2.0")

MOCK_CANDIDATES = (
    Candidate("mock-cheap", 1, 1024, False, 90),
    Candidate("mock-balanced", 2, 4096, False, 120),
)
MOCK_BUDGET_MICROS = 160
MOCK_OUTPUT_RESERVE = 64


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "developer", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Literal["nexus-auto"]
    messages: list[Message] = Field(min_length=1)
    stream: StrictBool = False


def request_error(code: str, message: str, param: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=400,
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
        "Provide nexus-auto, a nonempty list of text messages, and an optional boolean stream field.",
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "mock"}


@app.post("/v1/chat/completions")
def chat_completion(request: ChatRequest):
    if request.stream:
        return request_error("unsupported_streaming", "The mock gateway supports non-streaming responses.", "stream")

    # Mock usage counts UTF-8 bytes plus one unit per message. This is fixture accounting.
    prompt_units = sum(len(message.content.encode("utf-8", errors="replace")) + 1 for message in request.messages)
    decision = choose_model(
        RoutingRequest(
            session_id="ephemeral-mock",
            context_tokens=prompt_units + MOCK_OUTPUT_RESERVE,
            requires_tools=False,
            minimum_quality_tier=1,
            remaining_budget_micros=MOCK_BUDGET_MICROS,
        ),
        MOCK_CANDIDATES,
        now=0,
    )
    if decision.model is None:
        return request_error("no_eligible_model", "No mock model can fit the requested context.", "messages")

    content = f"Nexus mock completion from {decision.model}."
    completion_units = len(content.encode("utf-8"))
    return {
        "id": f"chatcmpl-{uuid4().hex}",
        "object": "chat.completion",
        "created": int(time()),
        "model": decision.model,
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
    }
