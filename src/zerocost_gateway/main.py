"""Operational and authenticated compatibility endpoints."""

import hmac
from importlib.metadata import version
from ipaddress import ip_address

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    AuthenticationError,
    GatewayError,
    LocalQuotaExhausted,
    ProviderRateLimitError,
)
from zerocost_gateway.settings import Settings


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
    app.add_middleware(RequestSizeLimit, limit=settings.max_request_bytes)
    if settings.execution_mode in {"mock", "replay"}:
        from zerocost_gateway.core.mock import SYNTHETIC_HEADER, SYNTHETIC_HEADER_VALUE
        from zerocost_gateway.core.recording import REPLAY_HEADER_VALUE

        marker = (
            SYNTHETIC_HEADER_VALUE if settings.execution_mode == "mock" else REPLAY_HEADER_VALUE
        )
        app.add_middleware(SyntheticMarker, name=SYNTHETIC_HEADER, value=marker)

    async def authenticate(request: Request, authorization: str | None = Header(default=None)):
        expected = settings.gateway_api_key.get_secret_value() if settings.gateway_api_key else ""
        scheme, _, supplied = (authorization or "").partition(" ")
        if (
            not expected
            or scheme.lower() != "bearer"
            or not supplied
            or not hmac.compare_digest(supplied.encode(), expected.encode())
        ):
            raise AuthenticationError()
        if settings.execution_mode in {"record", "replay"} or settings.cache_enabled:
            # M07.3/M07.4: the stable storage principal, derived only here, after
            # authentication, from the verified bearer (never from bodies, prompts or
            # other headers).
            request.state.storage_principal = app.state.service.storage_principal(supplied)
        return app.state.service.client_identity(supplied)

    @app.exception_handler(GatewayError)
    async def gateway_error(request: Request, exc: GatewayError):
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
            return StreamingResponse(sink.events(), media_type="text/event-stream")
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
