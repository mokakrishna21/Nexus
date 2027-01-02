"""Configuration, pricing and provider boundary for live text completions."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
import openai
from cryptography.fernet import Fernet
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    model_validator,
)

from nexus_router import Candidate, Request, choose_model, rejections

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,96}$")]
Positive = Annotated[int, Field(strict=True, gt=0, le=10**10)]


class Model(BaseModel):
    """Rates in microdollars per million tokens, including the cached input subset."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    model: Identifier
    tier: Positive
    context: Positive
    input_rate: Positive
    output_rate: Positive
    cached_rate: Annotated[int, Field(strict=True, ge=0)] | None = None

    @model_validator(mode="after")
    def check_rate(self):
        if self.cached_rate is not None and self.cached_rate > self.input_rate:
            raise ValueError("Cached rate exceeds input rate")
        return self

    def price(self, prompt: int, completion: int, cached: int = 0) -> int:
        rate = self.input_rate if self.cached_rate is None else self.cached_rate
        total = (prompt - cached) * self.input_rate + cached * rate + completion * self.output_rate
        return (total + 999_999) // 1_000_000


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    database: Path
    data_key: SecretStr
    api_key: SecretStr
    metrics_key: SecretStr
    clients: dict[Identifier, SecretStr] = Field(min_length=1, max_length=128)
    models: dict[Identifier, Model] = Field(min_length=1, max_length=32)
    daily_limit: Positive
    base_url: str = "https://api.openai.com/v1"
    timeout: int = Field(default=45, ge=1, le=180)
    max_output: int = Field(default=1024, ge=1, le=32768)
    rpm: int = Field(default=60, ge=1, le=10000)
    concurrency: int = Field(default=8, ge=1, le=128)

    @model_validator(mode="after")
    def check_config(self):
        url = urlsplit(self.base_url)
        local = url.hostname in {"127.0.0.1", "::1", "localhost"} and url.scheme == "http"
        if (
            not url.hostname
            or (url.scheme != "https" and not local)
            or url.username is not None
            or url.query
            or url.fragment
            or "\\" in self.base_url
        ):
            raise ValueError("Use a trusted HTTPS provider URL or loopback HTTP")
        if str(self.database) in (".", ":memory:") or {"nexus-auto", "s1", "r1", "r0"}.intersection(
            self.models
        ):
            raise ValueError("Use a persistent database and distinct model aliases")
        Fernet(self.data_key.get_secret_value().encode())
        keys = [s.get_secret_value() for s in [*self.clients.values(), self.metrics_key]]
        if any(not re.fullmatch(r"[!-~]{32,256}", key) for key in keys):
            raise ValueError("Use high-entropy client and metrics keys of at least 32 characters")
        provider = self.api_key.get_secret_value()
        if (
            not re.fullmatch(r"[!-~]+", provider)
            or len(set(keys + [provider, self.data_key.get_secret_value()])) != len(keys) + 2
        ):
            raise ValueError("Use separate nonempty credentials")
        return self

    @classmethod
    def load(cls):
        try:
            return cls(
                database=os.environ["NEXUS_DB"],
                data_key=os.environ["NEXUS_DATA_KEY"],
                api_key=os.environ["OPENAI_API_KEY"],
                metrics_key=os.environ["NEXUS_METRICS_KEY"],
                clients=TypeAdapter(dict[str, str]).validate_json(os.environ["NEXUS_CLIENT_KEYS"]),
                models=TypeAdapter(dict[str, Model]).validate_json(os.environ["NEXUS_MODELS"]),
                daily_limit=int(os.environ["NEXUS_DAILY_MICROS"]),
                **{
                    field: os.environ["NEXUS_" + field.upper()]
                    for field in ("base_url", "timeout", "max_output", "rpm", "concurrency")
                    if "NEXUS_" + field.upper() in os.environ
                },
            )
        except (KeyError, ValueError, TypeError):
            raise RuntimeError("Invalid live configuration. Check docs/operations.md.") from None


class TextMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "developer", "user", "assistant"]
    content: str = Field(max_length=65536)


class Chat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Identifier
    messages: list[TextMessage] = Field(min_length=1, max_length=128)
    max_completion_tokens: Positive | None = None
    stream: Literal[False] = False


class GatewayError(Exception):
    def __init__(self, status: int, code: str, *, rejected: bool = False):
        super().__init__(code)
        self.status, self.code, self.rejected = status, code, rejected


@dataclass(frozen=True)
class Selection:
    alias: str
    reserve: int
    reason: str
    rejected_by: dict[str, list[str]]


def select(config: Settings, chat: Chat, available: int, pin: str | None) -> Selection:
    limit = chat.max_completion_tokens or config.max_output
    if limit > config.max_output:
        raise GatewayError(400, "output_limit")
    # Conservative heuristic for text and chat framing, never a provider token count.
    prompt = 32 + sum(16 + len(m.content.encode("utf-8")) for m in chat.messages)
    req = Request("live", prompt + limit, False, 1, max(0, available))
    options = [
        Candidate(alias, m.tier, m.context, False, m.price(prompt, limit))
        for alias, m in config.models.items()
        if chat.model in ("nexus-auto", alias)
    ]
    if not options:
        raise GatewayError(400, "unknown_model")
    decision = choose_model(req, options, now=0, pinned_alias=pin)
    rejected = {c.alias: rejections(req, c) for c in options}
    if not decision.model:
        if pin and pin not in rejected:
            raise GatewayError(409, "session_model_changed")
        relevant = [rejected[pin]] if pin else list(rejected.values())
        if any(reasons == ["budget"] for reasons in relevant):
            raise GatewayError(429, "daily_budget_exhausted")
        raise GatewayError(400, decision.reason)
    reason = "fixed_alias" if chat.model != "nexus-auto" else decision.reason
    return Selection(decision.model, decision.required_budget_micros, reason, rejected)


class Usage(BaseModel):
    model_config = ConfigDict(strict=True)
    prompt_tokens: int = Field(ge=1, le=100_000_000)
    completion_tokens: int = Field(ge=0, le=100_000_000)
    total_tokens: int
    prompt_tokens_details: dict | None = None


class Provider:
    def __init__(self, config: Settings, transport=None):
        self.config = config
        self.client = openai.AsyncOpenAI(
            api_key=config.api_key.get_secret_value(),
            base_url=config.base_url,
            max_retries=0,
            timeout=config.timeout,
            http_client=httpx.AsyncClient(
                transport=transport, follow_redirects=False, trust_env=False, timeout=config.timeout
            ),
        )

    async def complete(self, alias: str, chat: Chat) -> tuple[dict, int]:
        rate = self.config.models[alias]
        try:
            raw = await self.client.chat.completions.with_raw_response.create(
                model=rate.model,
                messages=[m.model_dump() for m in chat.messages],
                max_completion_tokens=chat.max_completion_tokens or self.config.max_output,
                stream=False,
                store=False,
            )
            # Validate uncoerced billing fields before the SDK parses the completion.
            usage = Usage.model_validate(raw.http_response.json()["usage"])
            response = raw.parse()
            cached = (usage.prompt_tokens_details or {}).get("cached_tokens", 0)
            choice = response.choices[0]
            if (
                type(cached) is not int
                or not 0 <= cached <= usage.prompt_tokens
                or usage.total_tokens != usage.prompt_tokens + usage.completion_tokens
                or len(response.choices) != 1
                or choice.message.role != "assistant"
                or choice.finish_reason not in {"stop", "length", "content_filter"}
                or not isinstance(choice.message.content, str)
                or not isinstance(response.id, str)
                or type(response.created) is not int
            ):
                raise ValueError("Malformed provider response")
            # Whitelist returned fields. Provider extensions may contain private metadata.
            result = {
                "id": response.id,
                "created": response.created,
                "object": "chat.completion",
                "model": rate.model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": choice.finish_reason,
                        "message": {"role": "assistant", "content": choice.message.content},
                    }
                ],
                "usage": {
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "total_tokens": usage.total_tokens,
                    "prompt_tokens_details": {"cached_tokens": cached},
                },
            }
            return result, rate.price(usage.prompt_tokens, usage.completion_tokens, cached)
        except openai.APITimeoutError:
            raise GatewayError(504, "provider_timeout") from None
        except openai.APIStatusError as exc:
            if exc.status_code == 429:
                raise GatewayError(429, "provider_rate_limited", rejected=True) from None
            if exc.status_code in {400, 401, 403, 404, 422}:
                raise GatewayError(502, "provider_rejected", rejected=True) from None
            raise GatewayError(502, "provider_unavailable") from None
        except (
            openai.OpenAIError,
            httpx.HTTPError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            IndexError,
        ):
            raise GatewayError(502, "provider_invalid_or_unavailable") from None
