"""Operational and authenticated compatibility endpoints."""

import asyncio
import hmac
import time
from importlib.metadata import version
from ipaddress import ip_address

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    AuthenticationError,
    GatewayError,
    LocalQuotaExhausted,
    ProviderRateLimitError,
)
from zerocost_gateway.observability.metrics import Metrics
from zerocost_gateway.settings import Settings

COMPLETIONS_PATH = "/v1/chat/completions"
ERROR_CODE_STATE = "zerocost_error_code"  # sanitized GatewayError code of this request


class RequestSizeLimit:
    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/v1/chat/completions":
            return await self.app(scope, receive, send)
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            size += len(message.get("body", b""))
            if size > self.limit:
                scope.setdefault("state", {})[ERROR_CODE_STATE] = "request_too_large"
                response = JSONResponse(
                    {
                        "error": {
                            "message": "Request body too large.",
                            "type": "invalid_request_error",
                            "code": "request_too_large",
                            "param": None,
                        }
                    },
                    status_code=413,
                )
                return await response(scope, receive, send)
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


class RequestMetrics:
    """M08.1: one observation per completion request, over its whole HTTP lifecycle.

    Outermost middleware on ``/v1/chat/completions`` only (``/metrics``, ``/health``,
    ``/version`` and ``/v1/models`` are never counted as LLM requests). The duration runs
    from receipt to the last response byte, so a stream is measured until it ends.
    Outcomes: ``success`` (complete response below 400 and no in-stream error),
    ``error``, ``cancelled`` (the request task was cancelled) or ``interrupted`` (the
    response started but did not complete). The in-flight gauge is decremented in a
    ``finally`` block. Observation never changes the response or swallows an exception.
    """

    def __init__(self, app, metrics):
        self.app, self.metrics = app, metrics

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != COMPLETIONS_PATH:
            return await self.app(scope, receive, send)
        state = scope.setdefault("state", {})
        status, finished, outcome = None, False, "error"
        started = time.monotonic()
        self.metrics.request_started()

        async def tracked(message):
            nonlocal status, finished
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = True

        try:
            await self.app(scope, receive, tracked)
            if not finished:
                outcome = "interrupted"
            elif status < 400 and not state.get(ERROR_CODE_STATE):
                outcome = "success"
        except asyncio.CancelledError:
            outcome = "interrupted" if status is not None else "cancelled"
            raise
        except BaseException:
            outcome = "interrupted" if status is not None and not finished else "error"
            if status is None:
                state.setdefault(ERROR_CODE_STATE, "internal_error")
                status = 500  # what the server error handler will send
            raise
        finally:
            self.metrics.request_finished(
                outcome, status, state.get(ERROR_CODE_STATE), time.monotonic() - started
            )


class SyntheticMarker:
    """MOCK and REPLAY only: mark every response with a documented gateway header.

    ``X-ZeroCost-Synthetic: mock`` (synthetic) or ``replay`` (a recorded historical
    response). RECORD and LIVE responses are never marked.

    A header (plus ``system_fingerprint`` on completions) keeps OpenAI-compatible SDKs
    working; no non-standard body field is added.
    """

    def __init__(self, app, name: str, value: str):
        self.app = app
        self.header = (name.lower().encode("latin-1"), value.encode("latin-1"))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def marked(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), self.header]}
            await send(message)

        return await self.app(scope, receive, marked)


def is_loopback_request(request: Request) -> bool:
    """Accept only direct local connections; never trust forwarded addresses."""
    if any(
        header.lower() in {b"forwarded", b"x-forwarded-for", b"x-real-ip", b"x-forwarded-host"}
        for header, _ in request.scope.get("headers", [])
    ):
        return False
    client, server = request.scope.get("client"), request.scope.get("server")
    try:
        return bool(
            client
            and server
            and ip_address(client[0]).is_loopback
            and ip_address(server[0]).is_loopback
        )
    except (ValueError, TypeError):
        return False


def create_app(
    settings: Settings | None = None,
    service: CompletionService | None = None,
    *,
    local_development: bool = False,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    app = FastAPI(title="ZeroCost LLM Gateway", version=version("zerocost-gateway"))
    app.state.settings = settings
    app.state.service = service or build_service(settings)
    # One collector per service (process-local); a stub service without one gets its own.
    metrics = getattr(app.state.service, "metrics", None)
    if not isinstance(metrics, Metrics):
        metrics = Metrics(settings.execution_mode)
    app.state.metrics = metrics
    app.add_middleware(RequestSizeLimit, limit=settings.max_request_bytes)
    if settings.execution_mode in {"mock", "replay"}:
        from zerocost_gateway.core.mock import SYNTHETIC_HEADER, SYNTHETIC_HEADER_VALUE
        from zerocost_gateway.core.recording import REPLAY_HEADER_VALUE

        marker = (
            SYNTHETIC_HEADER_VALUE if settings.execution_mode == "mock" else REPLAY_HEADER_VALUE
        )
        app.add_middleware(SyntheticMarker, name=SYNTHETIC_HEADER, value=marker)
    app.add_middleware(RequestMetrics, metrics=metrics)  # last added: outermost

    def verify_bearer(request: Request, authorization: str | None) -> str:
        """The existing shared gateway key check; returns the verified bearer."""
        expected = settings.gateway_api_key.get_secret_value() if settings.gateway_api_key else ""
        scheme, _, supplied = (authorization or "").partition(" ")
        if (
            not expected
            or scheme.lower() != "bearer"
            or not supplied
            or not hmac.compare_digest(supplied.encode(), expected.encode())
        ):
            endpoint = {COMPLETIONS_PATH: "completions", "/v1/models": "models"}.get(
                request.url.path, "metrics"
            )
            metrics.authentication_failed(endpoint)
            raise AuthenticationError()
        return supplied

    async def authenticate(request: Request, authorization: str | None = Header(default=None)):
        supplied = verify_bearer(request, authorization)
        if settings.execution_mode in {"record", "replay"} or settings.cache_enabled:
            # M07.3/M07.4: the stable storage principal, derived only here, after
            # authentication, from the verified bearer (never from bodies, prompts or
            # other headers).
            request.state.storage_principal = app.state.service.storage_principal(supplied)
        return app.state.service.client_identity(supplied)

    @app.exception_handler(GatewayError)
    async def gateway_error(request: Request, exc: GatewayError):
        request.state.zerocost_error_code = exc.code  # sanitized code, for metrics only
        headers = {}
        if isinstance(exc, AuthenticationError):
            headers["WWW-Authenticate"] = "Bearer"
        if (
            isinstance(exc, (ProviderRateLimitError, LocalQuotaExhausted))
            and exc.retry_after is not None
        ):
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(
            {
                "error": {
                    "message": exc.message,
                    "type": exc.error_type,
                    "code": exc.code,
                    "param": None,
                }
            },
            status_code=exc.status,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        request.state.zerocost_error_code = "invalid_request"
        return JSONResponse(
            {
                "error": {
                    "message": "Invalid or unsupported request parameters.",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                    "param": None,
                }
            },
            status_code=400,
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "zerocost-gateway"}

    @app.get("/version")
    async def get_version() -> dict[str, str]:
        return {"version": version("zerocost-gateway")}

    async def authenticate_metrics(
        request: Request, authorization: str | None = Header(default=None)
    ):
        verify_bearer(request, authorization)  # no principal, store or service access

    @app.get("/metrics", dependencies=[Depends(authenticate_metrics)])
    async def get_metrics():
        """Prometheus text exposition of the process-local collector (M08.1).

        Reads memory only: no provider, credential, quota database or protected store.
        """
        return PlainTextResponse(
            metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8"
        )

    @app.get("/v1/models", dependencies=[Depends(authenticate)])
    async def models(request: Request):
        return {
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": 0, "owned_by": "zerocost-gateway"}
                for model in app.state.service.available_models(
                    owner_attested_local=local_development and is_loopback_request(request)
                )
            ],
        }

    @app.post("/v1/chat/completions", dependencies=[Depends(authenticate)])
    async def completions(
        body: CompletionRequest,
        request: Request,
        response: Response,
        client_identity: bytes = Depends(authenticate),
    ):
        if body.stream:
            from zerocost_gateway.core.streams import StreamSink

            sink = await StreamSink().start(
                app.state.service, body, local_development and is_loopback_request(request)
            )

            async def observed():
                # One terminal stream outcome per started stream (M08.1).
                outcome = "interrupted"
                try:
                    async for chunk in sink.events():
                        yield chunk
                    outcome = "success" if sink.error is None else "error"
                    if sink.error is not None:
                        request.state.zerocost_error_code = sink.error.code
                finally:
                    metrics.stream_finished(outcome)

            return StreamingResponse(observed(), media_type="text/event-stream")
        outcome_headers = {}
        result = await app.state.service.complete(
            body,
            owner_attested_local=local_development and is_loopback_request(request),
            client_identity=client_identity,
            storage_principal=getattr(request.state, "storage_principal", None),
            response_headers=outcome_headers,
        )
        response.headers.update(outcome_headers)  # RECORD or cache outcome; sanitized values
        return result

    return app


app = create_app()
