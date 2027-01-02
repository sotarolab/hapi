"""The hourly job (.github/workflows/archive.yml), read as text: a failed feed must not cost the hour's archive."""

import re
from pathlib import Path

WORKFLOW = (Path(__file__).parent.parent / ".github" / "workflows" / "archive.yml").read_text()


def step(command: str) -> str:
    """The lines of the step that runs `command`, up to the next step."""
    start = WORKFLOW.index(command)
    return WORKFLOW[start : WORKFLOW.find("\n      - ", start)]


def test_a_failed_feed_does_not_stop_the_hourly_run():
    for script in ("weather.py", "ivt_field.py", "live.py"):  # each reads feeds that drop a request now and then
        assert "continue-on-error: true" in step(f"run: python {script}"), script
    # a failure here is a fault of ours and must show
    for script in ("archive.py", "score.py", "score_gauges.py", "site.py"):
        assert "continue-on-error" not in step(f"run: python {script}"), script
    assert "if: ${{ !cancelled() }}" in step("run: python site.py")
    commit = step("name: Commit new files")
    assert "if: ${{ !cancelled() }}" in commit and re.search(r"git add data\n", commit) and "git push" in commit


def test_the_step_limits_fit_inside_the_job():
    limit = lambda text: int(re.findall(r"timeout-minutes: (\d+)", text)[0])
    scripts = ("archive.py", "weather.py", "ivt_field.py", "score.py", "live.py", "score_gauges.py")
    steps = [step(f"run: python {script}") for script in scripts]
    assert all("timeout-minutes" in s for s in steps)
    assert sum(limit(s) for s in steps) < limit(WORKFLOW[WORKFLOW.index("runs-on") :])  # the commit gets its turn


def test_gauge_scores_run_after_the_observations():
    at = lambda script: WORKFLOW.index(f"run: python {script}")
    assert at("live.py") < at("score_gauges.py") < at("site.py")  # after the hour's readings, before the page
    gauges = step("run: python score_gauges.py")
    assert "timeout-minutes: 2" in gauges and "if: ${{ !cancelled() }}" in gauges  # runs when live.py failed
    # its own failure does not cost the page or the commit: both run unless the job is cancelled
    assert "if: ${{ !cancelled() }}" in step("run: python site.py")
    assert "if: ${{ !cancelled() }}" in step("name: Commit new files")


def test_a_rejected_push_is_tried_again_after_a_rebase():
    commit = step("name: Commit new files")
    assert commit.count("git push") == 3 and commit.count("git pull --rebase") == 2


def test_the_provenance_job_cannot_write():
    text = (Path(__file__).parent.parent / ".github" / "workflows" / "provenance.yml").read_text()
    assert "contents: read" in text and "contents: write" not in text and "git push" not in text
