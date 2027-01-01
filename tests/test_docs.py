"""The documents state facts about the code. These tests fail when one of them goes stale."""

import re
from pathlib import Path

import archive
import points
import score

ROOT = Path(__file__).parent.parent
DOCS = [ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md"]


def test_readme_counts_match_the_code():
    text = (ROOT / "README.md").read_text()
    stated = lambda pattern: {int(n) for n in re.findall(pattern, text)}
    assert stated(r"(\d+) reservoir inflow points") == {len(archive.INFLOW)}
    assert stated(r"(\d+) flood gauges") == {len(archive.FLOOD)}
    assert stated(r"the (\d+) points with\s+clean records") == {len(score.SCORED)}
    # "Of the 17 reservoir points archived, 15 are on the page and 11 are scored."
    [line] = re.findall(r"Of the (\d+) reservoir points archived, (\d+) are on the page and (\d+) are scored", text)
    assert [int(n) for n in line] == [len(archive.INFLOW), len(points.RESERVOIRS), len(score.SCORED)]


def test_relative_links_point_to_files():
    found = 0
    for doc in DOCS:
        links = re.findall(r"\]\(([^)\s]+)\)", doc.read_text())
        local = [link.split("#")[0] for link in links if not link.startswith(("http", "#", "mailto:"))]
        found += len(local)
        missing = [link for link in local if not (doc.parent / link).exists()]
        assert not missing, f"{doc.name} links to {missing}"
    assert found, "no relative link found: the pattern no longer matches"
