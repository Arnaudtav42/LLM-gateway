"""M07.4: local protected-storage administration CLI (synthetic keys, temporary stores)."""

import base64
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from zerocost_gateway.core.cache import CACHE_CATEGORY
from zerocost_gateway.core.recording import RECORDING_CATEGORY
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage import admin
from zerocost_gateway.storage.config import open_protected_store
from zerocost_gateway.storage.payload import StoredCompletion


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


STORAGE_KEY, OTHER_STORAGE_KEY = encode(bytes(range(32))), encode(bytes(range(100, 132)))
GATEWAY_KEY, OTHER_GATEWAY_KEY = "synthetic-admin-gateway-key", "synthetic-other-gateway-key"
SECRET_TEXT = "SYNTHETIC-ADMIN-CONTENT-41be"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


def environment(base, key=STORAGE_KEY, gateway=GATEWAY_KEY, **extra):
    values = {
        "ZEROCOST_STORAGE_ENABLED": "true",
        "ZEROCOST_STORAGE_DATABASE": str(base / "store" / "protected.sqlite3"),
        "ZEROCOST_STORAGE_KEY": key,
        "ZEROCOST_QUOTA_DATABASE": str(base / "quota.sqlite3"),
    }
    if gateway is not None:
        values["ZEROCOST_GATEWAY_API_KEY"] = gateway
    values.update(extra)
    return values


def store_for(base, clock=None):
    settings = Settings(
        _env_file=None,
        storage_enabled=True,
        storage_database=str(base / "store" / "protected.sqlite3"),
        storage_key=SecretStr(STORAGE_KEY),
        quota_database=str(base / "quota.sqlite3"),
    )
    return open_protected_store(settings, clock=clock)


def populate(store, bearer, category, count, prefix="p"):
    principal = store.keys.principal_for_authenticated_bearer(bearer)
    ids = []
    for index in range(count):
        fingerprint = store.keys.fingerprint(principal, category, f"{prefix}-{index}".encode())
        payload = StoredCompletion(content=f"{SECRET_TEXT}-{index}", finish_reason="stop")
        ids.append(store.put(principal, category, fingerprint, "example-model", payload))
    return ids


def cli(monkeypatch, capsys, env, *argv):
    for name in [n for n in os.environ if n.startswith("ZEROCOST_")]:
        monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    code = admin.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def count(base, category=None):
    with sqlite3.connect(base / "store" / "protected.sqlite3") as db:
        if category is None:
            return db.execute("SELECT count(*) FROM entries").fetchone()[0]
        query = "SELECT count(*) FROM entries WHERE category=?"
        return db.execute(query, (category,)).fetchone()[0]


def test_stats_reports_sanitized_aggregates(base, monkeypatch, capsys):
    store = store_for(base)
    populate(store, GATEWAY_KEY, CACHE_CATEGORY, 2)
    populate(store, GATEWAY_KEY, RECORDING_CATEGORY, 1)
    code, out, err = cli(monkeypatch, capsys, environment(base), "stats")
    assert code == 0 and err == ""
    stats = json.loads(out)
    assert stats["entries"] == {"recording": 1, "exact_cache": 2}
    assert stats["schema_version"] == 2 and stats["encryptions_used"] == 3
    assert stats["encryption_limit"] == 2**31 and stats["budget_bytes"] == 104857600
    assert stats["logical_bytes"] > 0 and stats["expired_pending_cleanup"] == 0
    assert SECRET_TEXT not in out and STORAGE_KEY not in out and GATEWAY_KEY not in out


def test_list_shows_only_own_metadata_bounded(base, monkeypatch, capsys):
    store = store_for(base)
    own = populate(store, GATEWAY_KEY, CACHE_CATEGORY, 3)
    populate(store, OTHER_GATEWAY_KEY, CACHE_CATEGORY, 2, prefix="other")
    populate(store, GATEWAY_KEY, RECORDING_CATEGORY, 1)
    code, out, _ = cli(monkeypatch, capsys, environment(base), "list", "--category", "exact_cache")
    assert code == 0
    listing = json.loads(out)
    assert listing["count"] == 3 and {e["entry_id"] for e in listing["entries"]} == set(own)
    for entry in listing["entries"]:
        assert set(entry) == {
            "entry_id",
            "category",
            "alias",
            "created",
            "expires",
            "expired",
            "size_bytes",
        }
        assert entry["category"] == "exact_cache" and entry["expired"] is False
    for forbidden in (SECRET_TEXT, "fingerprint", "principal", "ciphertext", STORAGE_KEY):
        assert forbidden not in out
    code, out, _ = cli(monkeypatch, capsys, environment(base), "list", "--limit", "2")
    assert code == 0 and json.loads(out)["count"] == 2
    for limit in ("0", "501"):
        code, out, err = cli(monkeypatch, capsys, environment(base), "list", "--limit", limit)
        assert code == 2 and out == "" and err.strip() == "storage admin: storage_format"


def test_delete_removes_exactly_one_own_entry(base, monkeypatch, capsys):
    store = store_for(base)
    own = populate(store, GATEWAY_KEY, CACHE_CATEGORY, 2)
    other = populate(store, OTHER_GATEWAY_KEY, CACHE_CATEGORY, 1, prefix="other")
    env = environment(base)
    for category, entry in (
        ("recording", own[0]),  # wrong category
        ("exact_cache", other[0]),  # another principal's entry
        ("exact_cache", "0" * 32),  # missing
    ):
        code, out, err = cli(
            monkeypatch, capsys, env, "delete", "--category", category, "--entry-id", entry
        )
        assert code == 2 and err.strip() == "storage admin: storage_entry_not_found"
    assert count(base) == 3
    code, out, err = cli(
        monkeypatch, capsys, env, "delete", "--category", "exact_cache", "--entry-id", "../x"
    )
    assert code == 2 and err.strip() == "storage admin: storage_format"
    code, out, _ = cli(
        monkeypatch, capsys, env, "delete", "--category", "exact_cache", "--entry-id", own[0]
    )
    assert code == 0 and json.loads(out) == {
        "command": "delete",
        "category": "exact_cache",
        "deleted": 1,
    }
    assert count(base) == 2 and (base / "store" / "protected.sqlite3").exists()


def test_purge_is_a_dry_run_unless_confirmed_and_scoped(base, monkeypatch, capsys):
    store = store_for(base)
    populate(store, GATEWAY_KEY, CACHE_CATEGORY, 3)
    populate(store, GATEWAY_KEY, RECORDING_CATEGORY, 2)
    populate(store, OTHER_GATEWAY_KEY, CACHE_CATEGORY, 1, prefix="other")
    env = environment(base)
    code, out, _ = cli(monkeypatch, capsys, env, "purge", "--category", "exact_cache")
    assert code == 0 and json.loads(out)["dry_run"] is True
    assert json.loads(out)["matching"] == 3 and json.loads(out)["deleted"] == 0
    assert count(base) == 6
    code, _, err = cli(
        monkeypatch, capsys, env, "purge", "--category", "exact_cache", "--confirm", "recording"
    )
    assert code == 2 and err.strip() == "storage admin: storage_format" and count(base) == 6
    code, out, _ = cli(
        monkeypatch, capsys, env, "purge", "--category", "exact_cache", "--confirm", "exact_cache"
    )
    assert code == 0 and json.loads(out)["deleted"] == 3 and json.loads(out)["dry_run"] is False
    assert count(base, CACHE_CATEGORY) == 1  # the other principal's entry remains
    assert count(base, RECORDING_CATEGORY) == 2  # recordings untouched


def test_cleanup_removes_only_expired_entries(base, monkeypatch, capsys):
    fresh = store_for(base)
    populate(fresh, OTHER_GATEWAY_KEY, CACHE_CATEGORY, 1, prefix="new")
    populate(fresh, GATEWAY_KEY, RECORDING_CATEGORY, 1, prefix="rec")
    # Written "two hours ago" (a put prunes rows expired at its own clock, so these last).
    past = store_for(base, clock=lambda: int(time.time()) - 7200)
    populate(past, GATEWAY_KEY, CACHE_CATEGORY, 2, prefix="old")  # expired by now
    assert count(base) == 4
    code, out, _ = cli(monkeypatch, capsys, environment(base), "cleanup")
    assert code == 0 and json.loads(out)["deleted"] == 2
    assert json.loads(out)["scope"] == "expired_entries_all_principals"
    assert count(base) == 2


@pytest.mark.parametrize(
    "env_change, code_name",
    [
        ({"ZEROCOST_STORAGE_KEY": OTHER_STORAGE_KEY}, "storage_key_invalid"),
        ({"ZEROCOST_STORAGE_KEY": "not-a-key"}, "storage_key_invalid"),
        ({"ZEROCOST_STORAGE_ENABLED": "false"}, "storage_disabled"),
    ],
)
def test_wrong_key_or_disabled_storage_fails_closed(
    base, monkeypatch, capsys, env_change, code_name
):
    store_for(base)
    populate(store_for(base), GATEWAY_KEY, CACHE_CATEGORY, 1)
    for command in (["stats"], ["list"], ["cleanup"], ["purge", "--category", "exact_cache"]):
        code, out, err = cli(monkeypatch, capsys, {**environment(base), **env_change}, *command)
        assert code == 2 and out == "" and err.strip() == f"storage admin: {code_name}"
        assert "not-a-key" not in err and OTHER_STORAGE_KEY not in err
    assert count(base) == 1


def test_missing_store_is_never_created(base, monkeypatch, capsys):
    code, out, err = cli(monkeypatch, capsys, environment(base), "stats")
    assert code == 2 and err.strip() == "storage admin: storage_unavailable"
    assert not (base / "store").exists()


def test_principal_commands_require_the_gateway_key(base, monkeypatch, capsys):
    populate(store_for(base), GATEWAY_KEY, CACHE_CATEGORY, 1)
    env = environment(base, gateway=None)
    for command in (["list"], ["purge", "--category", "exact_cache", "--confirm", "exact_cache"]):
        code, _, err = cli(monkeypatch, capsys, env, *command)
        assert code == 2 and err.strip() == "storage admin: storage_format"
    assert count(base) == 1


def test_secrets_are_not_accepted_on_the_command_line(base, monkeypatch, capsys):
    for flag in ("--key", "--storage-key", "--gateway-api-key", "--database"):
        with pytest.raises(SystemExit) as raised:
            admin.main(["stats", flag, "value"])
        assert raised.value.code == 2
    capsys.readouterr()


def test_cli_runs_without_provider_quota_registry_or_network_modules(base):
    populate(store_for(base), GATEWAY_KEY, CACHE_CATEGORY, 1)
    probe = (
        "import sys, runpy\n"
        "sys.argv = ['admin', 'list']\n"
        "try:\n"
        "    runpy.run_module('zerocost_gateway.storage.admin', run_name='__main__')\n"
        "except SystemExit as exc:\n"
        "    assert exc.code in (0, None), exc.code\n"
        "loaded = [m for m in sys.modules if m.startswith(('zerocost_gateway.providers',"
        " 'zerocost_gateway.quotas', 'zerocost_gateway.routing', 'zerocost_gateway.config',"
        " 'zerocost_gateway.credentials', 'zerocost_gateway.core', 'litellm', 'httpx',"
        " 'openai', 'fastapi'))]\n"
        "assert not loaded, loaded\n"
    )
    env = {"PATH": "/usr/bin:/bin", **environment(base)}
    result = subprocess.run(
        [sys.executable, "-c", probe], env=env, cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert '"count": 1' in result.stdout and SECRET_TEXT not in result.stdout
