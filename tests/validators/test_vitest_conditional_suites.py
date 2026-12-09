import pytest

from maid_runner.core.types import ArtifactKind
from maid_runner.validators.typescript import TypeScriptValidator


@pytest.mark.parametrize("modifier", ["skipIf", "runIf"])
def test_conditional_suite_exposes_the_actual_registration_callback(modifier):
    source = f"""
        import {{ describe, it }} from 'vitest';
        describe.{modifier}(enabled)('conditional', () => {{
            it('registered', () => {{ expect(1).toBe(1) }});
            function unused() {{ it('unused', () => {{}}); }}
        }});
        describe.{modifier}(() => {{ it('predicate', () => {{}}) }});
        describe.{modifier}('uncurried', () => {{ it('invalid', () => {{}}) }});
        describe.unknown(enabled)('other', () => {{ it('other', () => {{}}) }});
    """
    validator = TypeScriptValidator()
    result = validator.collect_behavioral_artifacts(source, "conditions.test.ts")
    labels = [a.name for a in result.artifacts if a.kind == ArtifactKind.TEST_FUNCTION]
    assert labels == ["registered"]
    assert validator.get_test_function_bodies(source, "conditions.test.ts") == {
        "registered": "{ expect(1).toBe(1) }"
    }


@pytest.mark.parametrize("modifier", ["skipIf", "runIf"])
def test_curried_suites_with_options_register_only_the_suite_body(modifier):
    source = f"""
        describe.{modifier}(condition)('first', {{ timeout: 5000 }}, () => {{ it('first case', ()=>{{}}) }});
        describe.{modifier}(condition)('last', () => {{ it('second case', ()=>{{}}) }}, options);
        describe['unrelated'].{modifier}(condition)('bad', () => {{ it('unrelated', ()=>{{}}) }});
        describe.{modifier}()('empty', () => {{ it('no predicate', ()=>{{}}) }});
    """
    validator = TypeScriptValidator()
    results = validator.collect_behavioral_artifacts(source, "conditions.test.ts")
    assert [
        a.name for a in results.artifacts if a.kind == ArtifactKind.TEST_FUNCTION
    ] == ["first case", "second case"]
    assert set(validator.get_test_function_bodies(source, "conditions.test.ts")) == {
        "first case",
        "second case",
    }
