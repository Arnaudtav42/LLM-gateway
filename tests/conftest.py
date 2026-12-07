"""All default tests deny outbound network connections, including DNS."""

import socket
from datetime import datetime, timedelta, timezone

import pytest
from agent_harness.synthetic import (  # noqa: F401 (re-exported for tests)
    synthetic_limits,
    synthetic_registry,
    synthetic_settings,
)


def pytest_configure(config):
    # H01: a test with this marker pins a request the gateway currently refuses. It passes
    # because the refusal is today's documented behaviour; the capability itself is
    # UNSUPPORTED and must never be reported as a capability PASS.
    config.addinivalue_line(
        "markers",
        "baseline_refusal: pins a currently refused request (capability UNSUPPORTED)",
    )


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network access is forbidden in the test suite")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture(autouse=True)
def host_clock_steps_isolated(monkeypatch):
    """M08.4: keep the host's NTP clock steps out of tests that do not test clocks.

    Root cause of the intermittent M08.2 failure (see M08_4_VALIDATION_REPORT): macOS
    ``timed`` stepped the wall clock back 55.75 ms (``settimeofday``, adjust -0.0557 s)
    between a test's ``reserve`` and ``dispatch``; the ledger correctly refused the
    backward clock. Only the *default* ledger clock of in-process tests changes here: it
    is the real UTC wall clock, never allowed below its own previous reading. Production
    keeps ``utc_now``; tests that inject a clock (every clock-rollback test does) and
    child processes are unaffected. The refusal itself is covered by
    ``tests/integration/test_reliability_m08.py``.
    """
    import threading

    from zerocost_gateway.quotas.repository import QuotaRepository

    guard, last = threading.Lock(), []

    def wall_clock():
        now = datetime.now(timezone.utc)
        with guard:
            if last and now < last[0]:
                now = last[0]
            last[:] = [now]
        return now

    monkeypatch.setitem(QuotaRepository.__init__.__kwdefaults__, "clock", wall_clock)


@pytest.fixture
def verified_settings(tmp_path):
    return synthetic_settings(tmp_path)


@pytest.fixture
def owner_settings(verified_settings):
    now = datetime.now(timezone.utc)
    return verified_settings.model_copy(
        update={
            "verification_source": "owner_attested",
            "legacy_verified_account_id": "",
            "legacy_verified_credential_id": "",
            "legacy_verified_provider_model": "",
            "owner_account_plan": "free",
            "owner_payment_method": "none",
            "owner_no_charge_confirmed": True,
            "owner_local_development_authorized": True,
            "owner_attested_account_id": verified_settings.account_id,
            "owner_attested_credential_id": verified_settings.credential_id,
            "owner_attested_provider_model": verified_settings.provider_model,
            "verified_at": now - timedelta(minutes=1),
            "verification_expires_at": now + timedelta(hours=12),
        }
    )


@pytest.fixture
def registry_data():
    return synthetic_registry()
