"""Behavioral tests for the benchmark explanation in the agent surfaces.

An agent that reads /agents/benchmarks.json, /benchmarks.md or /llms.txt
instead of the leaderboard page gets the same explanation of what the MAID
Benchmark is: a summary and the points of the page's
"What makes this benchmark different" section, including the statement that
the results do not measure what MAID adds.
"""

import copy
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
PAGE = WEBSITE / "benchmarks" / "index.html"
SECTION_URL = "https://maidrunner.dev/benchmarks/#what-makes-it-different"
MARKDOWN_HEADING = "## What the MAID Benchmark is"


def _campaign() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _document() -> dict:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    return build_agent_benchmarks(_campaign())


def _text(markup: str) -> str:
    """Visible text: tags stripped, entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _markdown_section(markdown: str) -> str:
    assert markdown.count(MARKDOWN_HEADING) == 1
    return markdown.split(MARKDOWN_HEADING, 1)[1].split("\n## ", 1)[0]


def test_document_explains_the_benchmark_with_a_summary_and_points() -> None:
    about = _document()["about"]

    points = about["points"]

    assert set(about) == {"summary", "points", "page"}
    assert about["page"] == SECTION_URL
    assert "MAID Runner CLI" in about["summary"]
    assert points
    for point in points:
        assert set(point) == {"title", "text"}
        assert point["title"].strip() and point["text"].strip()
    assert len({point["title"] for point in points}) == len(points)


def test_document_explanation_names_each_part_of_the_maid_workflow() -> None:
    about = _document()["about"]

    text = " ".join(f"{point['title']} {point['text']}" for point in about["points"])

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
        "agent's review journal",
        "do not measure what MAID adds",
    ):
        assert phrase in text, phrase


def test_document_explanation_does_not_depend_on_the_runs() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    campaign = _campaign()
    fewer = copy.deepcopy(campaign)
    fewer["runs"] = [run for run in fewer["runs"] if run["family"] == "claude"]

    assert (
        build_agent_benchmarks(fewer)["about"]
        == build_agent_benchmarks(campaign)["about"]
    )


def test_schema_requires_the_explanation_and_rejects_other_shapes() -> None:
    import jsonschema
    from scripts.render_agent_surfaces import agent_benchmarks_schema

    validator = jsonschema.Draft202012Validator(agent_benchmarks_schema())
    document = _document()

    def changed(change) -> dict:
        variant = copy.deepcopy(document)
        change(variant)
        return variant

    invalid = {
        "no about": changed(lambda d: d.pop("about")),
        "extra about field": changed(lambda d: d["about"].update(verdict="best")),
        "no summary": changed(lambda d: d["about"].pop("summary")),
        "no points": changed(lambda d: d["about"].pop("points")),
        "no page": changed(lambda d: d["about"].pop("page")),
        "empty points": changed(lambda d: d["about"].update(points=[])),
        "other page": changed(lambda d: d["about"].update(page="https://example.com/")),
        "untitled point": changed(lambda d: d["about"]["points"][0].pop("title")),
        "extra point field": changed(
            lambda d: d["about"]["points"][0].update(weight=1)
        ),
        "non-text point": changed(lambda d: d["about"]["points"][0].update(text=7)),
    }

    assert validator.is_valid(document)
    for name, variant in invalid.items():
        assert not validator.is_valid(variant), name


def test_markdown_explains_the_benchmark_before_the_results() -> None:
    from scripts.render_agent_surfaces import render_benchmarks_markdown

    document = _document()

    markdown = render_benchmarks_markdown(document)
    section = _markdown_section(markdown)

    assert markdown.index(MARKDOWN_HEADING) < markdown.index(
        "## Best configuration per model"
    )
    assert document["about"]["summary"] in section
    for point in document["about"]["points"]:
        assert f"- **{point['title']}** {point['text']}" in section
    assert SECTION_URL in section


def test_markdown_explanation_renders_document_text_as_plain_text() -> None:
    from scripts.render_agent_surfaces import render_benchmarks_markdown

    document = _document()
    document["about"]["summary"] = "A <b>bold</b> claim | with a pipe"
    document["about"]["points"][0]["title"] = "<script>alert(1)</script>"

    section = _markdown_section(render_benchmarks_markdown(document))

    assert "<b>" not in section and "<script>" not in section
    assert "&lt;b&gt;bold&lt;/b&gt; claim \\| with a pipe" in section


def test_llms_txt_says_what_the_benchmark_is() -> None:
    from scripts.render_agent_surfaces import render_llms_txt

    document = _document()

    llms = render_llms_txt(document)
    benchmarks = llms.split("## Benchmarks", 1)[1].split("\n## ", 1)[0]

    assert document["about"]["summary"] in benchmarks
    assert benchmarks.index(document["about"]["summary"]) < benchmarks.index("- [")


def test_published_agent_files_carry_the_explanation() -> None:
    document = _document()

    published = json.loads(
        (WEBSITE / "agents" / "benchmarks.json").read_text(encoding="utf-8")
    )
    markdown = (WEBSITE / "benchmarks.md").read_text(encoding="utf-8")
    llms = (WEBSITE / "llms.txt").read_text(encoding="utf-8")
    schema = json.loads(
        (WEBSITE / "agents" / "benchmarks.schema.json").read_text(encoding="utf-8")
    )

    assert published["about"] == document["about"]
    assert document["about"]["summary"] in markdown
    assert document["about"]["summary"] in llms
    assert "about" in schema["required"]


def test_explanation_matches_the_leaderboard_page_copy() -> None:
    page = PAGE.read_text(encoding="utf-8")
    about = _document()["about"]

    hero = page.split('class="benchmarks-hero"', 1)[1].split("</section>", 1)[0]
    hero_paragraphs = [_text(p) for p in re.findall(r"<p>(.*?)</p>", hero, re.S)]
    section = page.split('id="what-makes-it-different"', 1)[1]
    section = section.split("</section>", 1)[0]
    page_points = [
        (_text(title), _text(text))
        for title, text in re.findall(
            r"<p>\s*<strong>(.*?)</strong>(.*?)</p>", section, re.S
        )
    ]

    assert len(hero_paragraphs) == 2
    assert about["summary"] == hero_paragraphs[1]
    assert page_points
    assert [(p["title"], p["text"]) for p in about["points"]] == page_points
