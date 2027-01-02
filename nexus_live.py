"""Authenticated live gateway. Run with uvicorn nexus_live:create_app --factory."""

import asyncio
import hmac
import logging
import re
import sqlite3
from contextlib import asynccontextmanager, suppress
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry.trace import StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import ValidationError

from nexus_provider import Chat, GatewayError, Provider, Settings
from nexus_store import Ledger
from nexus_telemetry import Telemetry

ROUTES = {
    "/health": "health",
    "/ready": "ready",
    "/metrics": "metrics",
    "/v1/chat/completions": "chat",
    "/v1/routing/predict": "preview",
    "/v1/models": "models",
}
MAX_BODY = 256 * 1024


def _auth(request: Request, config: Settings, metrics: bool) -> str:
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not values[0].startswith("Bearer "):
        raise GatewayError(401, "unauthorized")
    supplied = values[0][7:].encode()
    clients = {"metrics": config.metrics_key} if metrics else config.clients
    matched = None
    for name, key in clients.items():
        if hmac.compare_digest(supplied, key.get_secret_value().encode()):
            matched = name
    if matched is None:
        raise GatewayError(401, "unauthorized")
    return matched


def _header(request, name):
    values = request.headers.getlist("x-nexus-" + name)
    if not values:
        return None
    if len(values) != 1 or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", values[0]):
        raise GatewayError(400, "invalid_header")
    return values[0]


async def _body(request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise GatewayError(415, "json_required")
    body = bytearray()
    async with asyncio.timeout(15):
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise GatewayError(413, "payload_too_large")
            body.extend(chunk)
    try:
        return Chat.model_validate_json(body, strict=True)
    except ValidationError:
        raise GatewayError(400, "invalid_request") from None


def _error(status, code):
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    return JSONResponse(
        {"error": {"type": "gateway_error", "code": code, "message": code.replace("_", " ")}},
        status_code=status,
        headers=headers,
    )


def create_app(config: Settings | None = None, *, transport=None, exporter=None) -> FastAPI:
    cfg = config or Settings.load()
    db = Ledger(cfg)
    obs = Telemetry(exporter)
    slots = asyncio.Semaphore(cfg.concurrency)

    async def cleanup():
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(db.maintain)
            except (OSError, RuntimeError, sqlite3.Error):
                obs.events.labels("maintenance_failed").inc()

    @asynccontextmanager
    async def lifespan(app):
        # Prevent SDK request bodies or URLs from appearing in SDK debug logs.
        for logger in ("openai", "httpx", "httpcore"):
            logging.getLogger(logger).setLevel(logging.WARNING)
        app.state.provider = Provider(cfg, transport)
        job = asyncio.create_task(cleanup())
        try:
            yield
        finally:
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job
            await app.state.provider.client.close()
            await asyncio.to_thread(obs.provider.shutdown)

    app = FastAPI(
        title="Nexus",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.ledger = db
    app.state.telemetry = obs

    @app.middleware("http")
    async def observe(request: Request, call_next):
        start = perf_counter()
        route = ROUTES.get(request.scope["path"], "other")
        request.state.outcome = "ok"
        with obs.span("nexus." + route) as span:
            trace_id = format(span.get_span_context().trace_id, "032x")
            request.state.trace_id = trace_id
            try:
                if route not in {"health", "ready"}:
                    request.state.tenant = _auth(request, cfg, route == "metrics")
                response = await call_next(request)
            except GatewayError as error:
                request.state.outcome = error.code
                response = _error(error.status, error.code)
            except TimeoutError:
                request.state.outcome = "request_timeout"
                response = _error(408, request.state.outcome)
            except (sqlite3.Error, OSError, RuntimeError):
                request.state.outcome = "service_unavailable"
                response = _error(503, request.state.outcome)
            except Exception:  # noqa: BLE001 - refuse to expose library exception details
                request.state.outcome = "internal_error"
                response = _error(500, request.state.outcome)
            if response.status_code >= 400:
                span.set_status(StatusCode.ERROR)
                if request.state.outcome == "ok":
                    request.state.outcome = "http_error"
            span.set_attribute("http.response.status_code", response.status_code)
            span.set_attribute("nexus.outcome", request.state.outcome)
            obs.record(route, response.status_code, start, trace_id, request.state.outcome)
            response.headers["x-nexus-trace-id"] = trace_id
            response.headers["cache-control"] = "no-store"
            if hasattr(request.state, "rid"):
                response.headers["x-nexus-request-id"] = request.state.rid
            return response

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": "live"}

    @app.get("/ready")
    async def ready():
        await asyncio.to_thread(db.ready)
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics():
        obs.update_ledger(await asyncio.to_thread(db.totals))
        return Response(
            generate_latest(obs.registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    @app.get("/v1/models")
    async def models():
        return {
            "object": "list",
            "data": [
                {"id": alias, "object": "model", "owned_by": "nexus", "created": 0}
                for alias in ["nexus-auto", *cfg.models]
            ],
        }

    @app.post("/v1/chat/completions")
    @app.post("/v1/routing/predict")
    async def completion(request: Request):
        chat = await _body(request)
        sid = _header(request, "session-id")
        rid = _header(request, "request-id") or uuid4().hex
        request.state.rid = rid
        policy = _header(request, "policy")
        if policy and (policy not in ("r1", "s1") or chat.model != "nexus-auto"):
            raise GatewayError(400, "invalid_policy")
        if chat.model != "nexus-auto":
            policy = chat.model
        policy = policy or ("s1" if sid else "r1")
        preview = request.scope["path"] == "/v1/routing/predict"
        if slots.locked():
            raise GatewayError(503, "at_capacity")
        async with slots:
            with obs.span("nexus.select"):
                result = await asyncio.to_thread(
                    db.begin,
                    request.state.tenant,
                    sid,
                    rid,
                    chat,
                    policy,
                    preview,
                    request.state.trace_id,
                )
            if isinstance(result, dict):
                request.state.outcome = "replayed"
                return JSONResponse(result, headers={"x-nexus-replayed": "true"})
            selection = result.selection
            alias = selection.alias
            details = {
                "policy": policy,
                "alias": alias,
                "reason": selection.reason,
                "reserved_micros": selection.reserve,
            }
            if preview:
                return {**details, "rejected_by": selection.rejected_by}
            try:
                with (
                    obs.span("nexus.provider") as span,
                    obs.active.track_inprogress(),
                    obs.upstream.labels(alias).time(),
                ):
                    span.set_attribute("nexus.alias", alias)
                    try:
                        async with asyncio.timeout(cfg.timeout):
                            response, cost = await app.state.provider.complete(alias, chat)
                    except TimeoutError:
                        span.set_status(StatusCode.ERROR)
                        raise GatewayError(504, "provider_timeout") from None
                    except GatewayError:
                        span.set_status(StatusCode.ERROR)
                        raise
            except GatewayError as exc:
                await asyncio.to_thread(db.fail, result, exc.rejected)
                if not exc.rejected:
                    obs.events.labels("uncertain_charge").inc()
                raise
            response["nexus"] = {**details, "charged_micros": cost}
            with obs.span("nexus.settle"):
                await asyncio.to_thread(db.finish, result, response, cost)
            obs.settled(alias, response, cost)
            if cost > selection.reserve:
                obs.events.labels("reservation_exceeded").inc()
            request.state.outcome = "completed"
            return response

    return app
