"""H05.0: the owner's read-only ledger inventory tool. Synthetic temporary ledgers only.

Pins that ``snapshot`` never changes the source (including a live ``-wal``), captures
committed WAL content, refuses to overwrite, and that ``inventory``, ``compare`` and
``recent`` print no reservation or request identifier.
"""

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from zerocost_gateway.quotas.repository import SCHEMA

TOOL = Path(__file__).resolve().parents[2] / "scripts" / "ledger_inventory.py"
_spec = importlib.util.spec_from_file_location("ledger_inventory", TOOL)
inv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inv)


def _ledger(path, rows):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    for statement in SCHEMA:
        conn.execute(statement)
    for name in ("logical_request_id", "target_id", "target_fingerprint"):
        conn.execute(f"ALTER TABLE reservations ADD COLUMN {name} TEXT")
    conn.execute("ALTER TABLE policy_revisions ADD COLUMN format INTEGER NOT NULL DEFAULT 1")
    conn.execute("PRAGMA user_version=4")
    conn.execute("INSERT INTO metadata VALUES(1, 1800000000.0)")
    conn.execute("INSERT INTO definitions VALUES('groq-rpd', ?)", ("a" * 64,))
    conn.execute("INSERT INTO policy_revisions VALUES('groq-rpd', ?, 2)", ("b" * 64,))
    conn.execute(
        "INSERT INTO evidence_revisions VALUES('groq-rpd', 1800000000.0, 1800086400.0, ?)",
        ("owner note",),
    )
    ids = []
    for state, created, reserved, consumed, inflight, rid in rows:
        rid = rid or uuid.uuid4().hex
        ids.append(rid)
        conn.execute(
            "INSERT INTO reservations(id,request_id,state,created,expires,ended,inflight,"
            "target_id) VALUES(?,?,?,?,?,?,?,?)",
            (rid, f"req-{rid}", state, created, created + 60, created + 1.5, inflight, "t-groq"),
        )
        conn.execute(
            "INSERT INTO entries VALUES(?, 'groq-rpd', 'groq-scope', ?, ?)",
            (rid, reserved, consumed),
        )
    return conn, ids


def _digest(path):
    return {
        s: hashlib.sha256(Path(f"{path}{s}").read_bytes()).hexdigest()
        for s in ("", "-wal", "-shm")
        if os.path.exists(f"{path}{s}")
    }


def test_snapshot_keeps_source_unchanged_and_captures_wal(tmp_path, capsys):
    source = tmp_path / "quotas.sqlite3"
    writer, ids = _ledger(
        source,
        [
            ("COMMITTED", 1800000000.0, 900, 412, 0, None),
            ("UNKNOWN", 1800000100.0, 1500, None, 1, None),
            ("RELEASED", 1800000200.0, 700, None, 0, None),
        ],
    )
    assert os.path.getsize(f"{source}-wal") > 0  # committed content only in the WAL
    before = _digest(source)
    snap = tmp_path / "snap.sqlite3"
    inv.snapshot(str(source), str(snap))
    report = json.loads(capsys.readouterr().out)
    assert report["source_unchanged"] and report["snapshot_integrity"] == "ok"
    assert _digest(source) == before
    assert stat.S_IMODE(os.stat(snap).st_mode) == 0o600
    assert not os.path.exists(f"{snap}-wal")
    with closing(sqlite3.connect(snap)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 3
    with pytest.raises(SystemExit):
        inv.snapshot(str(source), str(snap))  # never overwrites
    writer.close()

    result = inv.inventory(str(snap))
    text = json.dumps(result)
    assert not any(rid in text for rid in ids)
    assert "req-" not in text and "owner note" not in text
    assert result["integrity_check"] == "ok" and result["user_version"] == 4
    assert result["states"]["UNKNOWN"]["holding_concurrency_slot"] == 1
    domain = result["quota_domains"]["groq-rpd @ groq-scope"]
    assert domain["COMMITTED"]["consumed"] == 412 and domain["UNKNOWN"]["reserved"] == 1500
    assert result["limits"]["groq-rpd"]["pin_format"] == 2
    assert result["audit"] == {"present": False}
    hashed = json.dumps(inv.inventory(str(snap), hash_ids=True))
    assert "groq-rpd" not in hashed and "t-groq" not in hashed

    copy = tmp_path / "copy.sqlite3"
    with closing(sqlite3.connect(snap)) as src, closing(sqlite3.connect(copy)) as dst:
        src.backup(dst)
    assert inv.stable(inv.inventory(str(copy))) == inv.stable(result)
    assert "file_sha256" not in inv.stable(result)

    recent = inv.recent(str(snap), 2)
    assert [r["ordinal"] for r in recent] == [1, 2]
    assert [r["state"] for r in recent] == ["UNKNOWN", "RELEASED"]
    assert not any(rid in json.dumps(recent) for rid in ids)


def test_compare_counts_shared_history_without_identifiers(tmp_path):
    shared = uuid.uuid4().hex
    a, ids_a = _ledger(tmp_path / "a.sqlite3", [("COMMITTED", 1800000000.0, 10, 5, 0, shared)])
    b, ids_b = _ledger(
        tmp_path / "b.sqlite3",
        [
            ("COMMITTED", 1800000000.0, 10, 5, 0, shared),
            ("COMMITTED", 1800009000.0, 10, 6, 0, None),
        ],
    )
    a.close()
    b.close()
    result = inv.compare(str(tmp_path / "a.sqlite3"), str(tmp_path / "b.sqlite3"))
    assert result["reservation_ids"] == {"a": 1, "b": 2, "shared": 1}
    assert result["limit_ids_with_identical_definition"] == 1
    assert result["activity"]["time_ranges_overlap"] is True
    assert not any(rid in json.dumps(result) for rid in ids_a + ids_b)


def test_refuses_a_source_that_changes_during_the_copy(tmp_path, monkeypatch):
    source = tmp_path / "quotas.sqlite3"
    writer, _ = _ledger(source, [("COMMITTED", 1800000000.0, 10, 5, 0, None)])
    real = inv._fingerprint
    calls = []

    def changing(path):
        calls.append(path)
        if len(calls) == 2:
            writer.execute("INSERT INTO cooldowns VALUES('groq-scope', 1.0)")
        return real(path)

    monkeypatch.setattr(inv, "_fingerprint", changing)
    with pytest.raises(SystemExit):
        inv.snapshot(str(source), str(tmp_path / "snap.sqlite3"))
    assert not (tmp_path / "snap.sqlite3").exists()
    writer.close()
