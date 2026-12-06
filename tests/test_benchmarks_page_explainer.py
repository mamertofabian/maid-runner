"""Behavioral tests for the benchmark explanation on /benchmarks/.

The page defines the MAID Benchmark in its hero and, below the generated
board, explains what makes it different from other coding benchmarks: the
plan is a YAML manifest, a deterministic CLI checks the work, independent
subagents review it, the agent records an Outcome, and hidden checks decide
the grade. The explanation must not claim the results measure what MAID adds.
"""

import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "website" / "benchmarks" / "index.html"
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"
SECTION_ID = "what-makes-it-different"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _text(markup: str) -> str:
    """Visible text: tags stripped, entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _hero(page: str) -> str:
    return page.split('class="benchmarks-hero"', 1)[1].split("</section>", 1)[0]


def _explanation(page: str) -> str:
    """The explanation section: a visible <section> in the page's layout."""
    tags = re.findall(rf'<section\b[^>]*\bid="{SECTION_ID}"[^>]*>', page)
    assert len(tags) == 1, f"expected one <section> with id {SECTION_ID}"
    tag = tags[0]
    assert "hidden" not in tag
    assert "benchmarks-section" in tag and re.search(r'class="section\b', tag)
    return page.split(tag, 1)[1].split("</section>", 1)[0]


def test_hero_defines_the_benchmark_and_links_to_the_explanation() -> None:
    page = _page()

    hero = _hero(page)
    text = _text(hero)

    assert page.index('class="benchmarks-hero"') < page.index(START)
    for phrase in ("MAID Runner CLI", "YAML manifest", "subagents", "Outcome"):
        assert phrase in text
    assert "graded on hidden tests it never sees" in text
    intro = hero.split('class="benchmarks-intro"', 1)[1]
    assert len(re.findall(r"<p\b", intro)) == 2
    assert f'href="#{SECTION_ID}"' in hero


def test_explanation_sits_between_the_board_and_the_method() -> None:
    page = _page()

    section = _explanation(page)
    position = page.index(f'id="{SECTION_ID}"')
    tag = page[page.rindex("<section", 0, position) : page.index(">", position)]

    assert page.index(END) < position < page.index('id="how-it-works"')
    heading = re.search(r'<h2 id="([^"]+)">([^<]+)</h2>', section)
    assert heading is not None
    assert f'aria-labelledby="{heading.group(1)}"' in tag
    assert "different" in heading.group(2)


def test_explanation_names_each_part_of_the_maid_workflow() -> None:
    text = _text(_explanation(_page()))

    for phrase in (
        "YAML manifest",
        "maid validate",
        "maid plan lock",
        "maid verify",
        "deterministic",
        "independent subagents",
        "Outcome",
        "hidden checks",
        "frozen repository",
        "harness",
        "agent's review journal",
        "for corroboration",
        "existing codebase",
    ):
        assert phrase in text, phrase


def test_explanation_gives_each_point_its_own_led_paragraph() -> None:
    section = _explanation(_page())

    body = section.split('class="benchmarks-intro"', 1)[1]

    assert len(re.findall(r"<p>\s*<strong>[^<]+</strong>", body)) >= 6


def test_explanation_does_not_claim_maid_raises_scores() -> None:
    page = _page()

    text = _text(_hero(page) + _explanation(page)).lower()

    for claim in (
        "better than",
        "outperform",
        "higher score",
        "raises scores",
        "improves scores",
        "improves results",
        "best benchmark",
        "swe-bench",
    ):
        assert claim not in text, claim


def test_explanation_says_the_results_do_not_measure_what_maid_adds() -> None:
    page = _page()

    section = _explanation(page)

    assert "do not measure what MAID adds" in _text(section)
    assert 'href="#benchmarks-limits-title"' in section


def test_explanation_links_resolve_to_anchors_on_the_page() -> None:
    page = _page()

    copy = _hero(page) + _explanation(page)
    fragments = re.findall(r'href="#([^"]+)"', copy)

    assert fragments
    for fragment in fragments:
        assert page.count(f'id="{fragment}"') == 1, fragment


def test_explanation_leaves_run_counts_to_the_generated_board() -> None:
    page = _page()

    text = _text(_hero(page) + _explanation(page))

    assert not re.search(r"\d", text)
