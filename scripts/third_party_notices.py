"""Generate the third-party notice bundle for the container image (M09.2).

Run with the interpreter of the environment being distributed, for example inside the
image build:

    /app/.venv/bin/python scripts/third_party_notices.py --apache-license LICENSE \
        --python-license /usr/local/lib/python3.12/LICENSE.txt > THIRD_PARTY_NOTICES.txt

For every installed distribution except this project it records the name, version and
declared licence, and copies every licence, notice, copying or authors file shipped in its
``.dist-info``. Distributions that ship no such file are listed under "Missing licence
files" with the text the release supplies for them (``KNOWN_MISSING``); an unknown one makes
the script fail, so a dependency change cannot silently drop a notice. Output is sorted
and deterministic. It reads only installed package metadata: no network, no project data.
"""

import argparse
import importlib.metadata as metadata
import re
import sys
from pathlib import Path

PROJECT = "zerocost-gateway"
NOTICE_FILE = re.compile(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", re.IGNORECASE)
# Distributions known to ship no licence file in their wheel, with the licence their
# metadata declares. Their full licence text is supplied once in this bundle.
KNOWN_MISSING = {"tokenizers": "Apache-2.0"}
# Native code statically linked into a wheel without its own notice in .dist-info.
EMBEDDED = {
    "cryptography": (
        "The cryptography wheels statically link OpenSSL (4.1.1 at the time of writing; "
        'report it with `python -c "from cryptography.hazmat.backends.openssl.backend '
        'import backend; print(backend.openssl_version_text())"`). OpenSSL 3.0 and later '
        "is licensed under the Apache License 2.0 (full text above). Copyright (c) "
        "1998-2026 The OpenSSL Project Authors; Copyright (c) 1995-1998 Eric A. Young, "
        "Tim J. Hudson. Source: https://github.com/openssl/openssl"
    ),
}
RULE = "=" * 78


def declared_licence(dist):
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    classifiers = [
        c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License")
    ]
    if classifiers:
        return " / ".join(classifiers)
    text = (meta.get("License") or "").strip().splitlines()
    return text[0][:120] if text else "UNDECLARED"


def notice_files(dist):
    files = [
        f
        for f in dist.files or []
        if ".dist-info" in str(f) and NOTICE_FILE.search(f.name) and f.name != "RECORD"
    ]
    return sorted(files, key=str)


def generate(apache_license: Path, python_license: Path | None) -> str:
    dists = {}
    for dist in metadata.distributions():
        name = re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()
        if name != PROJECT:
            dists[name] = dist
    out = [
        "ZeroCost LLM Gateway: third-party notices for the container image",
        RULE,
        "",
        "This image redistributes the software listed below, each under its own licence.",
        "The project itself is licensed under the Apache License 2.0 (/app/LICENSE,",
        "/app/NOTICE). Debian packages: see /app/licenses/DEBIAN_PACKAGES.tsv and",
        "/usr/share/doc/<package>/copyright. Source availability: see",
        "/app/licenses/SOURCES.txt.",
        "",
        "Python distributions in /app/.venv:",
        "",
    ]
    for name in sorted(dists):
        dist = dists[name]
        out.append(f"  {dist.metadata['Name']} {dist.version}  [{declared_licence(dist)}]")
    missing = sorted(n for n in dists if not notice_files(dists[n]))
    unknown = [n for n in missing if n not in KNOWN_MISSING]
    if unknown:
        raise SystemExit(f"no licence file and no supplied text for: {', '.join(unknown)}")
    out += ["", RULE, "Missing licence files", RULE, ""]
    for name in missing:
        out.append(
            f"{dists[name].metadata['Name']} {dists[name].version} ships no licence file; its "
            f"metadata declares {KNOWN_MISSING[name]}. The full Apache License 2.0 text is "
            "reproduced below under 'Apache License 2.0'."
        )
    if not missing:
        out.append("(none)")
    out += ["", RULE, "Apache License 2.0", RULE, "", apache_license.read_text().rstrip(), ""]
    if python_license is not None and python_license.is_file():
        out += [RULE, "CPython (interpreter in the base image)", RULE, ""]
        out += [python_license.read_text(errors="replace").rstrip(), ""]
    for name in sorted(dists):
        dist = dists[name]
        out += [RULE, f"{dist.metadata['Name']} {dist.version}  [{declared_licence(dist)}]", RULE]
        for file in notice_files(dist):
            out += ["", f"--- {file.name} ---", ""]
            out.append(Path(file.locate()).read_text(errors="replace").rstrip())
        if name in EMBEDDED:
            out += ["", "--- embedded native code ---", "", EMBEDDED[name]]
        out.append("")
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apache-license", type=Path, required=True)
    parser.add_argument("--python-license", type=Path)
    args = parser.parse_args(argv)
    sys.stdout.write(generate(args.apache_license, args.python_license))


if __name__ == "__main__":
    main()
