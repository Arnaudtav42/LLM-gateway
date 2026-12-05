"""Local, read-only operator diagnostics (M08.3).

    python -m zerocost_gateway.doctor [--json] [--skip-integrity]

Reads only the trusted local environment (``ZEROCOST_*`` variables, as the gateway does)
and the files it names. It never creates, migrates, recovers, renews, delivers, cleans up,
decrypts, resolves credentials or contacts a provider; see
``zerocost_gateway/diagnostics/checks.py`` for the exact guarantees and the check contract.

Output: human-readable by default; ``--json`` prints one stable JSON document
(``doctor_version`` 1) with ``summary`` and ``checks``. Each check has ``id``,
``component``, ``status`` (OK, WARNING, ERROR, DISABLED, NOT_APPLICABLE, NOT_VERIFIED),
``basis`` (local_fact, owner_attested, recorded_evidence, not_verified), ``summary``,
``details`` and ``action``. Timestamps are UTC ISO 8601 with ``+00:00``.

Exit codes:

- 0: no ERROR and no WARNING;
- 1: at least one WARNING, no ERROR;
- 2: at least one ERROR (including invalid configuration);
- 3: the doctor itself failed (an unexpected internal error in a check); the report says
  which component, and nothing is presented as verified;
- 64: invalid command-line usage.

``--skip-integrity`` omits SQLite ``quick_check`` on the quota ledger (it reads every page).
"""

import argparse
import json
import sys

EXIT_OK, EXIT_WARNING, EXIT_ERROR, EXIT_INTERNAL, EXIT_USAGE = 0, 1, 2, 3, 64
MARK = {
    "OK": "OK",
    "WARNING": "WARN",
    "ERROR": "ERROR",
    "DISABLED": "OFF",
    "NOT_APPLICABLE": "N/A",
    "NOT_VERIFIED": "UNVERIFIED",
}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"doctor: invalid usage ({message})", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def _parser():
    parser = _Parser(
        prog="python -m zerocost_gateway.doctor",
        description="ZeroCost read-only operator diagnostics (local operator only)",
    )
    parser.add_argument("--json", action="store_true", help="stable machine-readable output")
    parser.add_argument(
        "--skip-integrity", action="store_true", help="skip SQLite quick_check on the ledger"
    )
    return parser


def exit_code(report) -> int:
    summary = report["summary"]
    if summary["internal_failure"]:
        return EXIT_INTERNAL
    return {"OK": EXIT_OK, "WARNING": EXIT_WARNING, "ERROR": EXIT_ERROR}[summary["status"]]


def render(report) -> str:
    counts = report["summary"]["counts"]
    lines = [
        f"ZeroCost doctor (read-only) at {report['generated_at']}",
        f"Overall: {report['summary']['status']}  "
        + "  ".join(f"{name} {count}" for name, count in counts.items() if count),
        report["label"],
    ]
    component = None
    for check in report["checks"]:
        if check["component"] != component:
            component = check["component"]
            lines.append("")
            lines.append(component)
        basis = "" if check["basis"] == "local_fact" else f" [{check['basis']}]"
        lines.append(f"  {MARK[check['status']]:<10} {check['id']}: {check['summary']}{basis}")
        if check["action"]:
            lines.append(f"  {'':<10} -> {check['action']}")
    lines.append("")
    lines.append("Details: python -m zerocost_gateway.doctor --json")
    return "\n".join(lines)


def diagnose(settings_factory=None, *, now=None, integrity=True) -> dict:
    from pydantic import ValidationError

    from zerocost_gateway.diagnostics import checks

    if settings_factory is None:
        from zerocost_gateway.settings import Settings

        settings_factory = Settings
    try:
        settings = settings_factory()
    except ValidationError as exc:
        return checks.invalid_settings(exc.errors(include_input=False), now=now)
    return checks.run(settings, now=now, integrity=integrity)


def main(argv=None, *, settings_factory=None, now=None, out=None) -> int:
    args = _parser().parse_args(argv)
    out = out or sys.stdout
    try:
        report = diagnose(settings_factory, now=now, integrity=not args.skip_integrity)
    except Exception as exc:  # noqa: BLE001 - never a traceback, never a false OK
        print(f"doctor: internal failure ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL
    if args.json:
        out.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    else:
        out.write(render(report) + "\n")
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
