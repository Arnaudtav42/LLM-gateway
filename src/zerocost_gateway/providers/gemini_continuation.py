"""Bounded process-local Gemini continuation state; no credentials or prompts stored."""

import hashlib
import hmac
import json
import secrets
import threading
import time

from zerocost_gateway.domain.errors import ContinuationError


def _canonical_message(message):
    data = message.upstream()
    if data.get("role") == "assistant" and data.get("tool_calls"):
        if not data.get("content"):
            data["content"] = None
        for call in data["tool_calls"]:
            args = json.loads(call["function"]["arguments"])
            call["function"]["arguments"] = json.dumps(
                args, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
    return data


# H02 approved upper bounds: an operator may raise the defaults (600 s, 128 entries) up to
# these values; the per-entry payload limit stays 64 KiB and the stored payload total
# never exceeds 16 MiB.
MAX_TTL_SECONDS = 1800
MAX_ENTRIES = 256
MAX_ENTRY_BYTES = 65536
MAX_TOTAL_BYTES = 16 * 1024 * 1024


class ContinuationStore:
    """Store ordered native model parts behind a keyed transcript fingerprint.

    Entries expire ``ttl`` seconds after they are written; reads never extend them. A full
    store refuses new entries (no eviction), so an active conversation is never cut off
    silently.
    """

    def __init__(self, *, max_entries=128, max_bytes=65536, ttl=600, clock=time.monotonic):
        if (
            type(max_entries) is not int
            or not 1 <= max_entries <= MAX_ENTRIES
            or type(max_bytes) is not int
            or not 1 <= max_bytes <= MAX_ENTRY_BYTES
            or isinstance(ttl, bool)
            or not isinstance(ttl, (int, float))
            or not 0 < ttl <= MAX_TTL_SECONDS
            or max_entries * max_bytes > MAX_TOTAL_BYTES
        ):
            raise ValueError("Invalid continuation store bounds")
        self.max_entries, self.max_bytes, self.ttl, self.clock = max_entries, max_bytes, ttl, clock
        self._key = secrets.token_bytes(32)
        self._entries = {}
        self._slots = set()
        self._lock = threading.Lock()

    def _index(self, principal, target, prefix, assistant):
        if not isinstance(principal, bytes) or len(principal) != 32:
            raise ContinuationError()
        try:
            value = [
                principal.hex(),
                list(target),
                [_canonical_message(m) for m in prefix],
                _canonical_message(assistant),
            ]
            encoded = json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        except (ValueError, TypeError, RecursionError):
            raise ContinuationError() from None
        return hmac.digest(self._key, encoded, hashlib.sha256)

    def _prune(self, now):
        for key in [key for key, (expires, _, _) in self._entries.items() if expires <= now]:
            del self._entries[key]

    def reserve_slot(self):
        with self._lock:
            self._prune(self.clock())
            if len(self._entries) + len(self._slots) >= self.max_entries:
                raise ContinuationError()
            slot = secrets.token_bytes(32)
            self._slots.add(slot)
            return slot

    def release_slot(self, slot):
        with self._lock:
            self._slots.discard(slot)

    def save(self, principal, target, prefix, assistant, native_parts, *, slot=None):
        key = self._index(principal, target, prefix, assistant)
        try:
            payload = json.dumps(
                native_parts, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
        except (ValueError, TypeError, RecursionError):
            raise ContinuationError() from None
        if len(payload) > self.max_bytes:
            raise ContinuationError()
        with self._lock:
            now = self.clock()
            self._prune(now)
            existing = self._entries.get(key)
            if existing is not None:
                expires, original, tag = existing
                expected = hmac.digest(
                    self._key, key + repr(expires).encode() + b"\0" + original, hashlib.sha256
                )
                if (
                    (slot is not None and slot not in self._slots)
                    or not hmac.compare_digest(tag, expected)
                    or original != payload
                ):
                    raise ContinuationError()
                if slot is not None:
                    self._slots.remove(slot)
                return
            if (slot is not None and slot not in self._slots) or (
                slot is None and len(self._entries) + len(self._slots) >= self.max_entries
            ):
                raise ContinuationError()
            if slot is not None:
                self._slots.remove(slot)
            expires = now + self.ttl
            tag = hmac.digest(
                self._key, key + repr(expires).encode() + b"\0" + payload, hashlib.sha256
            )
            self._entries[key] = (expires, payload, tag)

    def get(self, principal, target, prefix, assistant):
        key = self._index(principal, target, prefix, assistant)
        with self._lock:
            self._prune(self.clock())
            entry = self._entries.get(key)
            if entry is None:
                raise ContinuationError()
            payload = entry[1]
            expected = hmac.digest(
                self._key, key + repr(entry[0]).encode() + b"\0" + payload, hashlib.sha256
            )
            if not hmac.compare_digest(entry[2], expected):
                raise ContinuationError()
        return json.loads(payload)
