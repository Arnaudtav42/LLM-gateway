"""H04.1 F2: building the application twice at startup changes nothing the second time.

``zerocost_gateway.main`` creates a module-level ``app`` at import, and
``python -m zerocost_gateway.local_server`` (which imports ``main``) then creates the app it
serves: two service builds per process start. Each build opens the quota ledger (recovery,
cleanup, limit pinning) and, when auditing is on, opens the audit database and drains it.

These tests pin that the second build is a no-op for every durable state (ledger rows,
audit outbox and delivered audit history, file set) except the ledger's clock high-water
mark, which every open advances (M08.4 clock-rollback protection) and which only moves
forward. Synthetic temporary data only.
"""

import sqlite3
import uuid
from contextlib import closing

import yaml

from zerocost_gateway.main import create_app
from zerocost_gateway.quotas.manager import manager_for
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository

LIMITS = [
    {
        "id": f"legacy-{metric.lower()}",
        "scope_id": "legacy",
        "metric": metric,
        "capacity": capacity,
        "window": window,
        "accounting_basis": "actual",
        "source": "local",
        "allow_estimates": metric == "TOKENS",
        "enabled": True,
    }
    for metric, capacity, window in (
        ("REQUESTS", 1000, {"type": "rolling", "duration_seconds": 60}),
        ("TOKENS", 1_000_000, {"type": "rolling", "duration_seconds": 60}),
        ("CONCURRENT_REQUESTS", 2, {"type": "concurrent"}),
    )
]


def tables(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        names = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        return {
            "user_version": db.execute("PRAGMA user_version").fetchone()[0],
            **{name: sorted(map(repr, db.execute(f'SELECT * FROM "{name}"'))) for name in names},
        }


def without_clock(path):
    """The ledger snapshot minus the clock high-water mark, returned separately."""
    rest = tables(path)
    rest.pop("metadata")
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        ((high_water,),) = db.execute("SELECT last_time FROM metadata").fetchall()
    return rest, high_water


def files(directory):
    return sorted(
        str(p.relative_to(directory))
        for p in directory.rglob("*")
        if not p.name.endswith(("-wal", "-shm"))
    )


def test_second_startup_build_changes_no_durable_state(verified_settings, tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(yaml.safe_dump({"quota_limits": LIMITS}))
    settings = verified_settings.model_copy(
        update={
            "quota_policy_file": str(policy),
            "quota_database": str(tmp_path / "data" / "quotas.sqlite3"),
            "audit_enabled": True,
            "audit_database": str(tmp_path / "audit" / "audit.sqlite3"),
        }
    )
    # A ledger left by a killed process: one orphaned DISPATCHED reservation.
    (tmp_path / "data").mkdir(mode=0o700)
    limits = tuple(QuotaLimit.model_validate(item) for item in LIMITS)
    repo = QuotaRepository(settings.quota_database)
    demand = {"legacy-requests": 1, "legacy-tokens": 100, "legacy-concurrent_requests": 1}
    orphan = repo.reserve(limits, demand, uuid.uuid4().hex)
    repo.dispatch(orphan)
    del repo

    first = create_app(settings)  # the import-time ``app`` of ``main``
    ledger_after_first, clock_after_first = without_clock(settings.quota_database)
    audit_after_first = tables(settings.audit_database)
    files_after_first = files(tmp_path)
    # The first build performed the real startup work: recovery and audit activation.
    assert ledger_after_first["user_version"] == 5
    assert any("'UNKNOWN'" in row for row in ledger_after_first["reservations"])

    second = create_app(settings, local_development=True)  # the app local_server serves
    assert first.state.service is not second.state.service
    ledger_after_second, clock_after_second = without_clock(settings.quota_database)
    assert ledger_after_second == ledger_after_first  # no second recovery, pruning or pin
    assert clock_after_second >= clock_after_first
    assert tables(settings.audit_database) == audit_after_first  # nothing delivered twice
    assert files(tmp_path) == files_after_first

    # Re-opening the ledger once more (a third build, a doctor-like reader) is also a no-op.
    manager_for(settings, None)
    assert without_clock(settings.quota_database)[0] == ledger_after_first
