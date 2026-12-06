"""M09.1: a hard ceiling on buffered (non-streaming) upstream response bodies.

The non-streaming adapters read a whole response into memory. Without a ceiling, an
upstream (or anything able to answer on its verified TLS endpoint) could make one request
allocate an arbitrary amount of memory before any validation runs. ``BoundedTransport``
wraps the real transport and, before any body byte is read:

* asks for an unencoded body (``Accept-Encoding: identity``, as the streaming adapter
  already does);
* refuses any ``Content-Encoding`` other than ``identity`` (``unsupported_content_encoding``):
  httpx would otherwise decompress gzip, deflate or zstd while buffering, and a small
  compressed body could expand without bound. The raw-byte limit below is therefore also
  the size of the body the client buffers;
* refuses a declared ``Content-Length`` above the ceiling (``response_too_large``).

While the body is read it counts the raw bytes of each chunk received from the wrapped
transport and stops as soon as the total exceeds the ceiling, whether the length was
missing, wrong or understated. The real transport reads at most 64 KiB per chunk, so at
most one chunk beyond the ceiling is ever allocated. Error responses (4xx/5xx) are read
through the same path, so their bodies are bounded too.

``MAX_RESPONSE_BYTES`` leaves 256 body bytes per output token at the gateway's hard cap of
4096 output tokens per request (``Settings.max_output_tokens``), far above any legitimate
response; adapters keep their own stricter checks (Gemini native: 128 KiB; at most 65536
content characters and 16 tool calls after normalization). ``ResponseRefused`` is
deliberately not an ``httpx.HTTPError``, so it is never mistaken for a transport failure;
adapters map it to ``ProviderResponseError(reason)``: the request reached the provider, so
the attempt is accounted as UNKNOWN with no retry and no fallback, like every other invalid
response. No body content is kept in the exception.
"""

import httpx

MAX_RESPONSE_BYTES = 1_048_576


class ResponseRefused(Exception):
    """An upstream body refused before or while it was read; ``reason`` is a fixed code."""

    REASONS = frozenset({"response_too_large", "unsupported_content_encoding"})

    def __init__(self, reason: str):
        if reason not in self.REASONS:
            reason = "response_too_large"
        super().__init__(reason)
        self.reason = reason


class _LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream, limit):
        self.stream, self.limit = stream, limit

    async def __aiter__(self):
        received = 0
        async for chunk in self.stream:
            received += len(chunk)
            if received > self.limit:
                raise ResponseRefused("response_too_large")
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


class BoundedTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport: httpx.AsyncBaseTransport, limit: int = MAX_RESPONSE_BYTES):
        self.transport, self.limit = transport, limit

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.headers["Accept-Encoding"] = "identity"
        response = await self.transport.handle_async_request(request)
        encodings = [
            value.strip().lower()
            for header in response.headers.get_list("content-encoding")
            for value in header.split(",")
        ]
        declared = response.headers.get("content-length", "")
        reason = None
        if any(value not in ("", "identity") for value in encodings):
            reason = "unsupported_content_encoding"
        elif declared.isascii() and declared.isdigit() and int(declared) > self.limit:
            reason = "response_too_large"
        if reason is not None:
            await response.aclose()
            raise ResponseRefused(reason)
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_LimitedStream(response.stream, self.limit),
            extensions=response.extensions,
        )

    async def aclose(self):
        await self.transport.aclose()
