"""Check the two rules the record rests on, from the commit history of the data branch. Never revise: a
forecast file, official or model, is added once and not changed or deleted. Before the outcome: a model
forecast is committed before the first time it predicts. The history is the record of when each file was
first seen, so nothing else is kept. The time is the commit's, as the job that made it wrote it.

Run: python provenance.py [checkout of the data branch]   (default: data-branch)
     needs the whole history and no file contents (a clone made with --filter=blob:none is enough);
     exits 1 when a file breaks a rule and is not in KNOWN
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from contract import DAILY, issued

OFFICIAL = ["hefs_daily", "hefs_hourly", "nwps_forecast", "nwm_short_range", "nwm_medium_range"]
MODELS = "forecasts"
# The first day of a daily forecast is the Pacific day after its issue (score.py); it starts at 08:00Z.
DAY_STARTS = timedelta(hours=8)
# The files that broke a rule and are let through, as (product, file name without .csv): the reason.
REISSUED = "issued at 04:26Z and again at 16:17Z on the daily job's first day, both before 2026-11-19"
KNOWN = {("quantile_inflow_v1_s0", "2026-11-18"): REISSUED, ("quantile_inflow_v2_s0", "2026-11-18"): REISSUED}


def history(repo: Path) -> list[tuple[str, str, datetime]]:
    """(A, M or D; path; commit time) for every change to a forecast file, oldest first. A history with a
    merge commit is refused: `git log` lists no files for one, so a change made in it would pass unseen. Both
    jobs that write the branch rebase."""
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    if int(git("rev-list", "--count", "--merges", "HEAD").stdout):
        raise SystemExit("BROKEN the history holds a merge commit, which this check cannot read")
    log = git(
        "log",
        "--reverse",
        "--no-renames",
        "--name-status",
        "--format=C %cI",
        "--",
        *(f"data/{d}" for d in [*OFFICIAL, MODELS]),
    ).stdout
    changes, when = [], datetime.min.replace(tzinfo=UTC)
    for line in log.splitlines():
        if line.startswith("C "):
            when = datetime.fromisoformat(line[2:]).astimezone(UTC)
        elif "\t" in line:
            status, path = line.split("\t")
            if path.endswith((".csv", ".gz")):  # the forecasts themselves, not a product's MODEL.json
                changes.append((status, path, when))
    return changes


def check(changes: list[tuple[str, str, datetime]]) -> tuple[Counter, list[tuple[str, str, str]]]:
    """The number of files added, official and model, and the findings as (rule, path, what happened): a
    file changed or deleted after it was added is `revised`; a model file committed at or after the first
    time it predicts is `late`."""
    stamp = lambda t: f"{t:%Y-%m-%dT%H:%MZ}"
    added: dict[str, datetime] = {}
    counts: Counter = Counter()
    found = []
    for status, path, when in changes:
        model = path.startswith(f"data/{MODELS}/")
        if status != "A" or path in added:
            what = "deleted" if status == "D" else "changed"
            found.append(("revised", path, f"added {stamp(added.get(path, when))}, {what} {stamp(when)}"))
            continue
        added[path] = when
        counts["model" if model else "official"] += 1
        named = issued(Path(path)) if model else None
        if named:  # a name that is no issue time is contract.py's to refuse
            issue, kind = named
            first = issue.replace(tzinfo=UTC) + kind[2] + (DAY_STARTS if kind is DAILY else timedelta(0))
            if when >= first:
                found.append(("late", path, f"committed {stamp(when)}, predicts from {stamp(first)}"))
    return counts, found


def main(repo: Path) -> int:
    counts, found = check(history(repo))
    reason = lambda path: KNOWN.get((Path(path).parts[2], Path(path).stem)) if len(Path(path).parts) > 3 else None
    broken = [f for f in found if reason(f[1]) is None]
    tally = Counter(rule for rule, _, _ in found)
    print(
        f"{counts['official']} official and {counts['model']} model forecast files; "
        f"{tally['revised']} revised, {tally['late']} late, {len(found) - len(broken)} of them known"
    )
    for (product, name), why in KNOWN.items():
        n = sum(Path(p).parts[2] == product and Path(p).stem == name for _, p, _ in found)
        print(f"KNOWN {product} {name}: {n} files, {why}")
    for rule, path, what in broken:
        print(f"BROKEN {rule} {path}: {what}", file=sys.stderr)
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "data-branch")))
