"""H05.2 owner checkpoint between live stages (standard library only; owner-run).

    python3 h05_2_checkpoint.py STAGE.jsonl BEFORE.json AFTER.json

- ``STAGE.jsonl`` is the output of ``h05_2_client.py`` for one stage, or of
  ``canary_first.py`` (H05.3; also while it pauses after request 1).
- ``BEFORE.json`` and ``AFTER.json`` are ``ledger_inventory.py recent --count 50`` taken
  just before and just after that stage (read-only snapshots).

New reservations are the rows of AFTER that BEFORE does not hold (compared as complete
records; no clock is used). The checkpoint passes only if:

- the client reported ``stage_result`` PASS (for canary output: every dispatched request
  reported PASS);
- the number of new reservations equals the number of requests the client counted as
  dispatched (a client count alone is not proof of dispatch, hence the ledger check);
- every new reservation is COMMITTED and holds no concurrency slot;
- in order, each reservation consumed exactly the usage the client saw: 1 on request
  limits, and on token limits the reported ``total_tokens`` (or ``prompt_tokens`` or
  ``completion_tokens`` for input- or output-token limits);
- no entry reserved more than 5,000 (the per-request ceiling of the H05.2 plan).

It prints PASS or STOP lines only (no identifiers) and exits 0 on PASS, 1 otherwise.
"""

import json
import sys
from collections import Counter

MAX_RESERVED = 5000


def _key(row):
    return json.dumps({k: v for k, v in row.items() if k != "ordinal"}, sort_keys=True)


def new_rows(before, after):
    """Rows of AFTER that BEFORE does not hold, in ledger order.

    A multiset difference on the complete row (state, times, entries): independent of the
    one-second precision of the printed times. A row that changed since BEFORE counts as
    new, which can only make the checkpoint stop.
    """
    remaining = Counter(_key(row) for row in before)
    result = []
    for row in sorted(after, key=lambda r: r["ordinal"]):
        if remaining[_key(row)]:
            remaining[_key(row)] -= 1
        else:
            result.append(row)
    return result


def check(stage_lines, before, after):
    problems = []
    records = [json.loads(line) for line in stage_lines if line.strip()]
    summary = next((r for r in records if "stage_result" in r), None)
    # A canary_first.py record with ``sent: false`` was never dispatched.
    requests = [r for r in records if "request" in r and r.get("sent", True) is not False]
    if summary is None:  # canary_first.py output (H05.3): every dispatched request must PASS
        if not requests or any(r.get("result") != "PASS" for r in requests):
            problems.append("a canary request result is not PASS")
        summary = {"stage_result": "PASS", "requests_dispatched": len(requests)}
    if summary.get("stage_result") != "PASS":
        problems.append("client stage_result is not PASS")
    new = new_rows(before, after)
    dispatched = summary.get("requests_dispatched") if summary else None
    if len(new) != dispatched or len(new) != len(requests):
        problems.append(f"ledger shows {len(new)} new reservation(s), client counted {dispatched}")
    for index, row in enumerate(new, 1):
        if row["state"] != "COMMITTED" or row["holding_concurrency_slot"]:
            problems.append(f"reservation {index}: state {row['state']}, not COMMITTED")
        reserved = [entry["reserved"] for entry in row["entries"].values()]
        if not reserved or max(reserved) > MAX_RESERVED:
            problems.append(f"reservation {index}: reserved above {MAX_RESERVED}")
        if index <= len(requests):
            usage = requests[index - 1].get("usage") or {}
            # Request limits consume 1; token limits consume the reported total (TOKENS), or
            # the prompt or completion count (INPUT_TOKENS, OUTPUT_TOKENS, as on Gemini).
            allowed = {1} | {
                usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
            consumed = {entry["consumed"] for entry in row["entries"].values()}
            if None in allowed or 1 not in consumed or not consumed <= allowed:
                problems.append(f"reservation {index}: consumed does not match reported usage")
    return problems, len(new)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3:
        sys.exit("usage: h05_2_checkpoint.py STAGE.jsonl BEFORE.json AFTER.json")
    with open(argv[0]) as stage, open(argv[1]) as first, open(argv[2]) as second:
        problems, count = check(stage.readlines(), json.load(first), json.load(second))
    for problem in problems:
        print("STOP:", problem)
    print(f"CHECKPOINT: {'PASS' if not problems else 'STOP'} ({count} new reservation(s))")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
