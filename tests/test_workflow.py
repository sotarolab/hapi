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
    for script in ("archive.py", "score.py", "site.py"):  # a failure here is a fault of ours and must show
        assert "continue-on-error" not in step(f"run: python {script}"), script
    assert "if: ${{ !cancelled() }}" in step("run: python site.py")
    commit = step("name: Commit new files")
    assert "if: ${{ !cancelled() }}" in commit and re.search(r"git add data\n", commit) and "git push" in commit


def test_the_step_limits_fit_inside_the_job():
    limit = lambda text: int(re.findall(r"timeout-minutes: (\d+)", text)[0])
    scripts = ("archive.py", "weather.py", "ivt_field.py", "score.py", "live.py")
    steps = [step(f"run: python {script}") for script in scripts]
    assert all("timeout-minutes" in s for s in steps)
    assert sum(limit(s) for s in steps) < limit(WORKFLOW[WORKFLOW.index("runs-on") :])  # the commit gets its turn


def test_a_rejected_push_is_tried_again_after_a_rebase():
    commit = step("name: Commit new files")
    assert commit.count("git push") == 3 and commit.count("git pull --rebase") == 2


def test_the_provenance_job_cannot_write():
    text = (Path(__file__).parent.parent / ".github" / "workflows" / "provenance.yml").read_text()
    assert "contents: read" in text and "contents: write" not in text and "git push" not in text
