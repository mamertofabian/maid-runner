"""Generated object type members retain their original names and locations."""

import pytest
from tree_sitter import Language, Parser
import tree_sitter_typescript

from maid_runner.validators._typescript_parse import parse_typescript_source
from maid_runner.validators.typescript import TypeScriptValidator


@pytest.mark.parametrize("suffix", [".ts", ".tsx"])
@pytest.mark.parametrize(
    "members",
    [
        "before: {}\nin_after: {}",
        "before: { name: string }\r\nin_after?: { Args: {}; Returns: boolean }",
        "before: {}\nin_after: {}\nin_more: {}",
        "before: {}\nin_first: string\nin_after: {}",
        "before: ({ name: string })\nin_after: {}",
    ],
)
def test_generated_members_keep_their_types_and_offsets(
    suffix: str, members: str
) -> None:
    source = "// Generated 🧪\nexport interface Fields {\n" + members + "\n}\n"
    result = TypeScriptValidator().collect_implementation_artifacts(
        source, "types" + suffix
    )
    assert result.errors == []
    fields = {a.name: a for a in result.artifacts if a.of == "Fields"}
    assert set(fields) == {
        line.split(":")[0].strip("?") for line in members.splitlines()
    }
    assert fields["in_after"].line == 3 + next(
        i for i, line in enumerate(members.splitlines()) if line.startswith("in_after")
    )
    assert fields["in_after"].type_annotation.replace(" ", "") == (
        "{Args:{};Returns:boolean}" if "Args" in members else "{}"
    )


@pytest.mark.parametrize(
    "second", ["in_after {}", "in_after??: {}", "in_after: { broken string }"]
)
def test_malformed_neighbor_still_returns_original_source_and_diagnostics(
    second: str,
) -> None:
    source = f"export type R = {{\n before: {{}}\n {second}\n}}\n"
    session = parse_typescript_source(
        source,
        "types.ts",
        Parser(Language(tree_sitter_typescript.language_typescript())),
        Parser(Language(tree_sitter_typescript.language_tsx())),
    )
    assert session.source_bytes == source.encode()
    assert session.parse_errors


def test_generated_alias_retains_unrelated_literal_and_statement_label() -> None:
    source = (
        "export const note = `example }\nin_label: {}`;\n"
        "if (flag) {}\nin_runtime: {}\n"
        "export interface Unrelated { in_ok: string; }\n"
        "export type R = {\n before: {}\n in_after: {}\n};\n"
    )
    session = parse_typescript_source(
        source,
        "types.ts",
        Parser(Language(tree_sitter_typescript.language_typescript())),
        Parser(Language(tree_sitter_typescript.language_tsx())),
    )
    assert session.parse_errors == []
    assert session.source_bytes == source.encode()
    assert b"in_label: {}" in session.tree.root_node.text
    assert b"in_runtime: {}" in session.tree.root_node.text
    assert b"Unrelated { in_ok: string; }" in session.tree.root_node.text
    result = TypeScriptValidator().collect_implementation_artifacts(source, "types.ts")
    assert result.errors == []
    alias = next(artifact for artifact in result.artifacts if artifact.name == "R")
    assert "in_after" in alias.type_annotation


@pytest.mark.parametrize(
    ("separator", "name"),
    [
        ("\n\n", "in_after"),
        ("\n/** Generated field */\n", "in_after"),
        ("\n", "in_2nd"),
    ],
)
def test_property_boundaries_survive_trivia_and_numeric_suffixes(
    separator: str, name: str
) -> None:
    source = "export interface R {\n before: {}" + separator + name + ": {}\n}\n"
    result = TypeScriptValidator().collect_implementation_artifacts(source, "types.ts")
    assert result.errors == []
    assert any(
        a.name == name and a.of == "R" and a.type_annotation == "{}"
        for a in result.artifacts
    )


@pytest.mark.parametrize("member", ["in_after: {}", "in_after?: string"])
def test_member_recovery_retains_an_independent_jsx_tag_mismatch(member: str) -> None:
    source = (
        "export const ui = <A></B>;\nexport interface R {\n before: {}\n "
        + member
        + "\n}\n"
    )
    result = TypeScriptValidator().collect_implementation_artifacts(source, "types.tsx")
    assert "Syntax error near line 1" in result.errors


@pytest.mark.parametrize("closing", ["ui.Button", "ui.Other"])
def test_recovered_tsx_compares_member_tag_names_across_comments(closing: str) -> None:
    source = (
        f"export const view = <ui /* component */ . Button></{closing}>;\n"
        "export interface Fields {\n before: {}\n in_after?: string\n}\n"
    )
    result = TypeScriptValidator().collect_implementation_artifacts(source, "types.tsx")
    assert result.errors == (
        [] if closing == "ui.Button" else ["Syntax error near line 1"]
    )
