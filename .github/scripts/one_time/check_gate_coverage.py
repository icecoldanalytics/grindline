#!/usr/bin/env python3
"""
Guards against a silent-failure regression in daily-build.yml: every step that
runs a pipeline script (has an `id`) must be named in the final "Fail the run
if any step failed" gate, or that step's failure would never turn the run red.

Run it after editing daily-build.yml:
    python .github/scripts/one_time/check_gate_coverage.py
Exit 0 if every id is gated, 1 (listing the gaps) otherwise. No deps beyond
PyYAML; falls back to a regex scan if PyYAML isn't installed.
"""
import os
import re
import sys

WF = os.path.join(os.path.dirname(__file__), "..", "..", "workflows", "daily-build.yml")
# Steps that legitimately have an id but are NOT pipeline work to gate:
# `freshness` IS gated; the gate step itself has no id. Nothing to exempt today,
# but list ids here if a non-gated helper step is ever added on purpose.
EXEMPT = set()


def step_ids_and_gate(text):
    # step ids: lines like "        id: fetch_data"
    ids = set(re.findall(r"^\s*id:\s*([A-Za-z0-9_-]+)\s*$", text, re.M))
    # the gate step references them as steps.<id>.outcome
    gated = set(re.findall(r"steps\.([A-Za-z0-9_-]+)\.outcome", text))
    return ids, gated


def main():
    with open(WF, encoding="utf-8") as f:
        text = f.read()
    ids, gated = step_ids_and_gate(text)
    ungated = (ids - gated) - EXEMPT
    phantom = gated - ids          # gate references a step id that no longer exists
    ok = True
    if ungated:
        ok = False
        print("::error::daily-build.yml steps with an id but NOT checked in the final gate "
              "(their failure would be invisible):")
        for s in sorted(ungated):
            print(f"  - {s}")
    if phantom:
        ok = False
        print("::error::final gate references step id(s) that no longer exist "
              "(rename/removal left the gate stale):")
        for s in sorted(phantom):
            print(f"  - {s}")
    if ok:
        print(f"gate-coverage: all {len(ids)} id'd steps are checked in the final gate.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
