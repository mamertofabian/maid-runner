"""Regressions for TypeScript identifiers spelled like the ``unique`` keyword."""

from __future__ import annotations

from maid_runner.core.types import ArtifactKind
from maid_runner.validators.typescript import TypeScriptValidator


def _collect(source: str, file_path: str = "src/lib/chunks.ts"):
    return TypeScriptValidator().collect_implementation_artifacts(source, file_path)


def test_local_unique_variable_after_less_than_collects_function() -> None:
    source = """export function chunks<T>(items: T[]): T[][] {
  const unique = Array.from(new Set(items));
  const rows: T[][] = [];
  for (let i = 0; i < unique.length; i += 200) rows.push(unique.slice(i, i + 200));
  return rows;
}
"""

    collected = _collect(source)

    assert collected.errors == []
    assert [(artifact.kind, artifact.name) for artifact in collected.artifacts] == [
        (ArtifactKind.FUNCTION, "chunks")
    ]


def test_unique_variable_comparison_in_tsx_collects_component() -> None:
    source = """export function Counter({ items }: { items: string[] }) {
  const unique = new Set(items);
  return <span>{items.length < unique.size ? "dupes" : "clean"}</span>;
}
"""

    collected = _collect(source, "src/components/Counter.tsx")

    assert collected.errors == []
    assert "Counter" in {artifact.name for artifact in collected.artifacts}


def test_unique_symbol_type_still_parses() -> None:
    source = """declare const brand: unique symbol;
export type Branded = { readonly [brand]: true };
export function isSmaller(i: number, unique: number[]): boolean {
  return i < unique.length;
}
"""

    collected = _collect(source)

    assert collected.errors == []
    assert {artifact.name for artifact in collected.artifacts} >= {
        "Branded",
        "isSmaller",
    }


def test_unique_repair_keeps_unrelated_syntax_errors() -> None:
    source = """export function chunks(items: string[]): number {
  const unique = new Set(items);
  if (0 < unique.size) return 1;
  const broken = ;
  return 0;
}
"""

    collected = _collect(source)

    assert collected.errors == ["Syntax error near line 4"]


def test_exported_function_named_unique_is_collected_by_its_own_name() -> None:
    source = """export const unique = (values: number[]) => values;
export function hasValues(values: number[]): boolean {
  return 0 < unique(values).length;
}
"""

    collected = _collect(source)

    assert collected.errors == []
    assert {artifact.name for artifact in collected.artifacts} == {
        "unique",
        "hasValues",
    }


def test_unique_repair_keeps_string_text_in_assertion_warnings() -> None:
    from maid_runner.core._test_assertions import check_test_assertions

    source = """import { it } from "vitest";

it("returns unique ids", () => {
  const unique = [1];
  for (let i = 0; i < unique.length; i++) {}
});
"""

    warnings = check_test_assertions(source, "src/ids.test.ts")

    assert [warning.message for warning in warnings] == [
        "Test 'returns unique ids' has no assertions in src/ids.test.ts"
    ]


def test_unique_inside_template_substitution_is_repaired() -> None:
    source = """export function label(items: string[]): string {
  const unique = new Set(items);
  return `${0 < unique.size ? "some" : "none"}`;
}
"""

    collected = _collect(source)

    assert collected.errors == []
    assert [artifact.name for artifact in collected.artifacts] == ["label"]
