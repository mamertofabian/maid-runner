"""Behavioral collection for const aliases of Vitest test factories."""

import pytest

from maid_runner.core.types import ArtifactKind
from maid_runner.validators.typescript import TypeScriptValidator


def _registrations(source):
    validator = TypeScriptValidator()
    path = "budget.test.ts"
    result = validator.collect_behavioral_artifacts(source, path)
    labels = [
        item.name
        for item in result.artifacts
        if item.kind == ArtifactKind.TEST_FUNCTION
    ]
    return labels, validator.get_test_function_bodies(source, path)


@pytest.mark.parametrize("factory", ["it", "test as check"])
@pytest.mark.parametrize("condition", ["skipIf", "runIf"])
def test_conditional_alias_registers_exact_label_and_callback(factory, condition):
    local = factory.split()[-1]
    source = f"""
        import {{ describe, {factory} }} from 'vitest';
        const buildIt = {local}.{condition}(!hasBuild);
        buildIt('module case', () => {{ expect(1).toBe(1); }});
        describe('budgets', () => {{
          buildIt('exact budget label', () => {{ expect(size).toBe(42); }});
        }});
    """
    assert _registrations(source) == (
        ["module case", "exact budget label"],
        {
            "module case": "{ expect(1).toBe(1); }",
            "exact budget label": "{ expect(size).toBe(42); }",
        },
    )


def test_only_bound_vitest_alias_calls_are_registered():
    source = """
        import { describe, it, type test as typeOnly } from 'vitest';
        import { it as other } from './another-runner';
        buildIt('too early', () => {});
        const buildIt = it.skipIf(false);
        const foreign = other.runIf(true);
        const typed = typeOnly.skipIf(false);
        const missing = it.skipIf();
        const extra = it.runIf(true, false);
        const custom = it.custom(false);
        let mutable = it.skipIf(false);
        foreign('foreign', () => {});
        typed('type only', () => {});
        missing('no predicate', () => {});
        extra('two predicates', () => {});
        custom('wrong factory', () => {});
        mutable('mutable', () => {});
        buildIt.only('member', () => {});
        holder.buildIt('method', () => {});
        buildIt(dynamicLabel, () => {});
        function unused() { buildIt('unused', () => {}); }
        describe('suite', (buildIt) => { buildIt('parameter', () => {}); });
        describe('suite', () => {
            const buildIt = other;
            buildIt('local', () => {});
        });
        describe('patterns', ({ caseFn: buildIt = other }) => { buildIt('destructured', () => {}); });
        describe('defaults', (otherFn = buildIt) => { buildIt('not shadowed', () => { expect(1).toBe(1); }); });
        describe('suite', () => { buildIt('actual', () => { expect(true).toBe(true); }); });
    """
    assert _registrations(source) == (
        ["not shadowed", "actual"],
        {
            "not shadowed": "{ expect(1).toBe(1); }",
            "actual": "{ expect(true).toBe(true); }",
        },
    )


def test_alias_registration_stays_in_direct_module_and_vitest_suite_bodies():
    source = """
        import { it, describe as suite } from 'vitest';
        const buildIt = it.skipIf(false);
        const tagged = it.skipIf`condition`;
        tagged('tagged', () => {});
        class Unused { field = buildIt('deferred', () => {}); }
        namespace Hidden {
            export const buildIt = () => {};
            buildIt('namespace', () => {});
        }
        const describe = (name, ignored) => {};
        describe('local suite', () => { buildIt('ignored callback', () => {}); });
        suite('outer', () => {
            function* helper() { var buildIt; }
            class Nested { static { var buildIt; } }
            buildIt(/* reason */ 'actual', () => { expect(true).toBe(true); });
            suite.skipIf(false)('inner', () => buildIt('inner case', () => { expect(2).toBe(2); }));
        });
        suite('shadowed suite', () => {
            const suite = () => {};
            suite('drops callback', () => { buildIt('unregistered', () => {}); });
        });
    """
    assert _registrations(source) == (
        ["actual", "inner case"],
        {
            "actual": "{ expect(true).toBe(true); }",
            "inner case": "{ expect(2).toBe(2); }",
        },
    )


def test_grouped_alias_calls_survive_parameterized_and_renamed_vitest_suites():
    source = """
        import { describe as test, it } from 'vitest';
        const buildIt = it.skipIf(false);
        /* grouped statement */ (buildIt('top', () => { expect(1).toBe(1); }));
        test('group', () => (buildIt('grouped', () => { expect(2).toBe(2); })));
        test.skip.each([1])('data %s', () => { buildIt('array case', () => {}); });
        test.each`value\n${1}`('data $value', () => { buildIt('table case', () => {}); });
    """
    labels, bodies = _registrations(source)
    assert labels == ["top", "grouped", "array case", "table case"]
    assert bodies == {
        "top": "{ expect(1).toBe(1); }",
        "grouped": "{ expect(2).toBe(2); }",
        "array case": "{}",
        "table case": "{}",
    }
