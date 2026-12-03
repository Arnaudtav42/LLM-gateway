import concurrent.futures

import pytest

from zerocost_gateway.domain.contracts import ChatMessage
from zerocost_gateway.domain.errors import ContinuationError
from zerocost_gateway.providers.gemini_continuation import ContinuationStore


def assistant(call_id="gmc_test", arguments='{"x":1}'):
    return ChatMessage.model_validate(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "lookup", "arguments": arguments},
                }
            ],
        }
    )


def test_store_binds_target_client_prefix_and_assistant():
    store = ContinuationStore()
    prefix = [ChatMessage(role="user", content="hello")]
    parts = [
        {
            "functionCall": {"name": "lookup", "args": {"x": 1}},
            "thoughtSignature": "sensitive-synthetic-signature",
        }
    ]
    store.save(b"a" * 32, ("target-a", "fingerprint-a"), prefix, assistant(), parts)
    assert (
        store.get(
            b"a" * 32, ("target-a", "fingerprint-a"), prefix, assistant(arguments='{ "x": 1 }')
        )
        == parts
    )
    cases = [
        (b"b" * 32, ("target-a", "fingerprint-a"), prefix, assistant()),
        (b"a" * 32, ("target-b", "fingerprint-a"), prefix, assistant()),
        (b"a" * 32, ("target-a", "fingerprint-b"), prefix, assistant()),
        (
            b"a" * 32,
            ("target-a", "fingerprint-a"),
            [ChatMessage(role="user", content="other")],
            assistant(),
        ),
        (b"a" * 32, ("target-a", "fingerprint-a"), prefix, assistant(arguments='{"x":2}')),
    ]
    for case in cases:
        with pytest.raises(ContinuationError):
            store.get(*case)
    assert "sensitive-synthetic-signature" not in repr(store)
    assert "hello" not in repr(list(store._entries.keys()))


def test_expiry_capacity_size_and_restart_are_fail_closed():
    now = [10.0]
    store = ContinuationStore(max_entries=1, max_bytes=100, ttl=5, clock=lambda: now[0])
    prefix = [ChatMessage(role="user", content="hello")]
    target, client = ("target", "fingerprint"), b"a" * 32
    parts = [{"text": "synthetic"}]
    store.save(client, target, prefix, assistant(), parts)
    with pytest.raises(ContinuationError):
        store.save(client, target, prefix, assistant("gmc_other"), parts)
    with pytest.raises(ContinuationError):
        ContinuationStore().get(client, target, prefix, assistant())
    now[0] = 15.0
    with pytest.raises(ContinuationError):
        store.get(client, target, prefix, assistant())
    with pytest.raises(ContinuationError):
        store.save(client, target, prefix, assistant(), [{"text": "x" * 101}])
    store.save(client, target, prefix, assistant(), parts)
    assert store.get(client, target, prefix, assistant()) == parts


def test_concurrent_store_access_is_bounded():
    store = ContinuationStore(max_entries=8)
    prefix = [ChatMessage(role="user", content="hello")]
    target, client = ("target", "fingerprint"), b"a" * 32

    def put(index):
        try:
            store.save(client, target, prefix, assistant(f"gmc_{index}"), [{"text": "x"}])
            return True
        except ContinuationError:
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(put, range(32)))
    assert sum(outcomes) == 8
    assert len(store._entries) == 8


def test_corrupted_metadata_or_expiry_cannot_be_reassociated():
    store = ContinuationStore()
    prefix = [ChatMessage(role="user", content="hello")]
    target, client = ("target", "fingerprint"), b"a" * 32
    store.save(client, target, prefix, assistant(), [{"thoughtSignature": "original"}])
    key = next(iter(store._entries))
    expires, payload, tag = store._entries[key]
    store._entries[key] = (expires, payload.replace(b"original", b"replaced"), tag)
    with pytest.raises(ContinuationError):
        store.get(client, target, prefix, assistant())
    with pytest.raises(ContinuationError):
        store.save(client, target, prefix, assistant(), [{"thoughtSignature": "replaced"}])
    store._entries[key] = (expires + 60, payload, tag)
    with pytest.raises(ContinuationError):
        store.get(client, target, prefix, assistant())


def test_identical_repeated_response_reuses_state_without_extending_expiry():
    now = [10.0]
    store = ContinuationStore(ttl=5, clock=lambda: now[0])
    prefix = [ChatMessage(role="user", content="hello")]
    target, client = ("target", "fingerprint"), b"a" * 32
    message = ChatMessage(role="assistant", content="same answer")
    parts = [{"text": "same answer", "thoughtSignature": "original"}]
    store.save(client, target, prefix, message, parts)
    now[0] = 14.0
    slot = store.reserve_slot()
    store.save(client, target, prefix, message, parts, slot=slot)
    assert not store._slots
    with pytest.raises(ContinuationError):
        store.save(client, target, prefix, message, [{"text": "same answer"}])
    assert store.get(client, target, prefix, message) == parts
    now[0] = 15.0
    with pytest.raises(ContinuationError):
        store.get(client, target, prefix, message)


def test_concurrent_lookups_preserve_principal_and_prefix_isolation():
    """Concurrent readers only ever receive the entry bound to their own context (M06-V)."""
    store = ContinuationStore()
    target = ("target", "fingerprint")
    contexts = []
    for index in range(16):
        principal = bytes([index % 4]) * 32
        prefix = [ChatMessage(role="user", content=f"conversation-{index}")]
        parts = [{"text": "x", "thoughtSignature": f"signature-{index}"}]
        store.save(principal, target, prefix, assistant(f"gmc_{index}"), parts)
        contexts.append((principal, prefix, f"gmc_{index}", parts))

    def lookup(job):
        own, other = contexts[job % 16], contexts[(job * 7 + 3) % 16]
        mine = store.get(own[0], target, own[1], assistant(own[2]))
        if other is own:
            return mine == own[3]
        try:
            # Someone else's assistant turn on this reader's own prefix and principal.
            store.get(own[0], target, own[1], assistant(other[2]))
        except ContinuationError:
            return mine == own[3]
        return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        assert all(pool.map(lookup, range(512)))
