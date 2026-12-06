"""M09.2 release-packaging regression tests: static checks of the distribution files."""

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SHA256 = re.compile(r"@sha256:[0-9a-f]{64}(\s|$)")


def project_version():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def dockerfile():
    return (ROOT / "Dockerfile").read_text()


def test_every_base_image_is_pinned_by_digest():
    froms = [line for line in dockerfile().splitlines() if line.startswith("FROM ")]
    assert len(froms) == 3
    for line in froms:
        image = line.split()[1]
        assert SHA256.search(image), line
        assert ":" in image.split("@")[0], f"keep the readable tag: {line}"


def test_runtime_image_removes_pip_and_ships_notices():
    runtime = dockerfile().split("\nFROM ")[-1]
    for path in (
        "/usr/local/lib/python3.12/site-packages/pip ",
        "/usr/local/lib/python3.12/ensurepip/_bundled/pip-*.whl",
        "/usr/local/bin/pip ",
    ):
        assert path in runtime
    for notice in ("THIRD_PARTY_NOTICES.txt", "DEBIAN_PACKAGES.tsv", "SOURCES.txt"):
        assert notice in runtime
    assert "chmod 0700 /app/data" in runtime
    assert "\nUSER gateway\n" in runtime


def test_image_version_label_matches_the_package():
    label = re.search(r'org\.opencontainers\.image\.version="([^"]+)"', dockerfile())
    assert label and label.group(1) == project_version()


def test_docker_build_context_allows_only_the_packaging_inputs():
    allowed = {
        line[1:]
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.startswith("!")
    }
    assert {"scripts/third_party_notices.py", "packaging/SOURCES.txt"} <= allowed
    assert not any(entry.startswith(("config", "data", ".env", "tests")) for entry in allowed)
    assert (ROOT / ".dockerignore").read_text().splitlines()[0] == "**"


def test_changelog_documents_the_package_version():
    assert f"## [{project_version()}]" in (ROOT / "CHANGELOG.md").read_text()


def test_sdist_excludes_only_repository_process_documents():
    hatch = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    sdist = hatch["targets"]["sdist"]
    assert set(sdist["exclude"]) == {"/AGENTS.md", "/CLAUDE.md", "/docs/milestones"}
    assert "only-include" not in sdist and "include" not in sdist
    for kept in ("src", "tests", "LICENSE", "NOTICE", "README.md", "pyproject.toml", "uv.lock"):
        assert (ROOT / kept).exists()
        assert not any(kept.startswith(rule.lstrip("/")) for rule in sdist["exclude"])


REPOSITORY = "https://github.com/Arnaudtav42/LLM-gateway"


def test_repository_url_is_consistent_and_no_placeholder_remains():
    urls = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["urls"]
    assert urls == {
        "Homepage": REPOSITORY,
        "Repository": REPOSITORY,
        "Issues": f"{REPOSITORY}/issues",
    }
    assert f'org.opencontainers.image.source="{REPOSITORY}"' in dockerfile()
    assert f"git clone {REPOSITORY}.git" in (ROOT / "README.md").read_text()
    assert f"git clone {REPOSITORY}.git" in (ROOT / "CONTRIBUTING.md").read_text()
    assert REPOSITORY in (ROOT / "packaging" / "SOURCES.txt").read_text()
    public = ["README.md", "CONTRIBUTING.md", "CHANGELOG.md", "pyproject.toml", "Dockerfile"]
    public += [str(p.relative_to(ROOT)) for p in (ROOT / "docs").glob("*.md")]
    for name in public:
        text = (ROOT / name).read_text()
        assert "<repository-url>" not in text, name
        for found in re.findall(r"github\.com/Arnaudtav42/([A-Za-z0-9._-]*[A-Za-z0-9_-])", text):
            assert found.removesuffix(".git") == "LLM-gateway", (name, found)


def test_compose_passes_the_gateway_key_through_without_a_value():
    service = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["gateway"]
    assert service["environment"] == {"ZEROCOST_GATEWAY_API_KEY": "${ZEROCOST_GATEWAY_API_KEY:-}"}
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert all(port.startswith("127.0.0.1:") for port in service["ports"])


def workflows():
    return sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_ci_workflows_are_least_privilege_and_pinned():
    assert workflows()
    for path in workflows():
        text = path.read_text()
        data = yaml.safe_load(text)
        triggers = data.get(True, data.get("on"))  # YAML 1.1 reads the key `on` as True
        assert "pull_request_target" not in triggers and "workflow_run" not in triggers
        assert data["permissions"] == {"contents": "read"}
        assert "secrets." not in text
        for name, job in data["jobs"].items():
            assert "permissions" not in job, name
            assert 0 < job["timeout-minutes"] <= 60, name
            for step in job["steps"]:
                if "uses" in step:
                    assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step
                if step.get("uses", "").startswith("actions/checkout@"):
                    assert step["with"]["persist-credentials"] is False


@pytest.fixture
def notices():
    spec = importlib.util.spec_from_file_location(
        "third_party_notices", ROOT / "scripts" / "third_party_notices.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeFile:
    """A ``PackagePath`` stand-in: a relative name that locates to a real file."""

    def __init__(self, relative, path):
        self.name = path.name
        self._relative = relative
        self._path = path

    def __str__(self):
        return self._relative

    def locate(self):
        return self._path


class FakeMetadata(dict):
    def get_all(self, key):
        value = self.get(key)
        return None if value is None else [value]


class FakeDist:
    def __init__(self, name, version, files, expression="MIT"):
        self.metadata = FakeMetadata({"Name": name, "License-Expression": expression})
        self.version = version
        self.files = files


def write_licence(tmp_path, dist_info, text):
    path = tmp_path / dist_info / "licenses" / "LICENSE"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    return FakeFile(f"{dist_info}/licenses/LICENSE", path)


def test_notice_bundle_copies_licences_and_flags_known_gaps(notices, tmp_path, monkeypatch):
    apache = tmp_path / "APACHE"
    apache.write_text("APACHE-TEXT")
    dists = [
        FakeDist("alpha", "1.0", [write_licence(tmp_path, "alpha-1.0.dist-info", "ALPHA-MIT")]),
        FakeDist("tokenizers", "0.1", [], "Apache-2.0"),
        FakeDist("cryptography", "2.0", [write_licence(tmp_path, "c-2.0.dist-info", "C-LIC")]),
        FakeDist("zerocost-gateway", "0.1.0", []),
    ]
    monkeypatch.setattr(notices.metadata, "distributions", lambda: dists)
    bundle = notices.generate(apache, None)
    assert "ALPHA-MIT" in bundle and "C-LIC" in bundle and "APACHE-TEXT" in bundle
    assert "tokenizers 0.1 ships no licence file; its metadata declares Apache-2.0" in bundle
    assert "statically link OpenSSL" in bundle
    assert "zerocost-gateway" not in bundle.split("Python distributions")[1].split(notices.RULE)[0]


def test_notice_bundle_fails_on_an_unreviewed_missing_licence(notices, tmp_path, monkeypatch):
    apache = tmp_path / "APACHE"
    apache.write_text("APACHE-TEXT")
    monkeypatch.setattr(notices.metadata, "distributions", lambda: [FakeDist("newdep", "1", [])])
    with pytest.raises(SystemExit, match="newdep"):
        notices.generate(apache, None)
