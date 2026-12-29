"""provenance.py on small repositories built here: each commit is given the time the test needs."""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import provenance

DAILY = "data/forecasts/m_v1/FOLC1/2026-11-20.csv"  # predicts from 2026-11-21 08:00Z
HOURLY = "data/forecasts/h_v1/GUEC1/2026-11-20T05Z.csv"  # predicts from 2026-11-20 06:00Z


def repo(tmp_path, *commits):
    """A repository with one commit per (path, text or None to delete, commit time)."""
    git = lambda *args, **env: subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        env={**os.environ, **env},
    )
    tmp_path.mkdir(exist_ok=True)
    git("init", "-q")
    for path, text, when in commits:
        p = tmp_path / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text) if text is not None else p.unlink()
        git("add", "-A")
        git("commit", "-q", "-m", "x", GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    return tmp_path


def test_a_rewritten_file_is_reported(tmp_path):
    r = repo(
        tmp_path,
        (DAILY, "a", "2026-11-20T14:00:00+00:00"),
        ("data/hefs_daily/FOLC1/20261120T124000Z.gz", "a", "2026-11-20T14:00:00+00:00"),
        (DAILY, "b", "2026-11-20T16:00:00+00:00"),
    )
    counts, found = provenance.check(provenance.history(r))
    assert counts == {"model": 1, "official": 1}
    assert found == [("revised", DAILY, "added 2026-11-20T14:00Z, changed 2026-11-20T16:00Z")]


def test_a_late_file_is_reported(tmp_path):
    late = [
        (DAILY, "a", "2026-11-21T08:00:00+00:00"),  # the Pacific day it predicts has begun
        (HOURLY, "a", "2026-11-20T06:30:00+00:00"),
    ]
    _, found = provenance.check(provenance.history(repo(tmp_path / "late", *late)))
    assert [(rule, path) for rule, path, _ in found] == [("late", DAILY), ("late", HOURLY)]
    assert found[0][2] == "committed 2026-11-21T08:00Z, predicts from 2026-11-21T08:00Z"
    early = [(DAILY, "a", "2026-11-21T07:59:00+00:00"), (HOURLY, "a", "2026-11-19T21:30:00-08:00")]  # 05:30Z
    assert provenance.check(provenance.history(repo(tmp_path / "early", *early)))[1] == []


def test_a_history_with_a_merge_is_refused(tmp_path):
    r = repo(tmp_path, (DAILY, "a", "2026-11-20T14:00:00+00:00"))
    git = lambda *args: subprocess.run(
        ["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True
    )
    git("commit", "-q", "--allow-empty", "-m", "left")
    git("checkout", "-q", "-b", "side", "HEAD~1")
    git("commit", "-q", "--allow-empty", "-m", "right")
    git("merge", "-q", "--no-ff", "--no-edit", "-")
    try:
        provenance.history(r)
    except SystemExit as e:
        assert "merge commit" in str(e)
    else:
        raise AssertionError("a merge commit passed")


def test_only_known_exceptions_pass(tmp_path, capsys):
    known = "data/forecasts/quantile_inflow_v2_s0/FOLC1/2026-11-18.csv"
    commits = [(known, "a", "2026-11-18T04:26:00+00:00"), (known, "b", "2026-11-18T16:17:00+00:00")]
    assert provenance.main(repo(tmp_path / "known", *commits)) == 0
    assert "1 revised, 0 late, 1 of them known" in capsys.readouterr().out
    gone = "data/nwps_forecast/GUEC1/20261120T124000Z.gz"
    more = [*commits, (gone, "a", "2026-11-20T13:00:00+00:00"), (gone, None, "2026-11-21T13:00:00+00:00")]
    assert provenance.main(repo(tmp_path / "broken", *more)) == 1
    assert f"BROKEN revised {gone}: added 2026-11-20T13:00Z, deleted 2026-11-21T13:00Z" in capsys.readouterr().err
