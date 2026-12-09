import pytest

from maid_runner.core._test_assertions import check_test_assertions


def test_named_callbacks_have_independent_labels_and_locations():
    source = """export async function checkInput() { expect(field).toHaveValue('claude'); }
function empty() { render(); }
it(
  'checks the input',
  checkInput,
);
it('empty callback', empty);
it('empty inline', () => { render(); });
"""
    errors = check_test_assertions(source, "form.test.ts")
    assert [(error.message, error.location.line) for error in errors] == [
        ("Test 'empty callback' has no assertions in form.test.ts", 7),
        ("Test 'empty inline' has no assertions in form.test.ts", 8),
    ]


@pytest.mark.parametrize(
    "helper,body,passes",
    [
        ("function verify() { expect(1).toBe(1); }", "verify();", True),
        ("async function verify() { expect(1).toBe(1); }", "verify();", False),
        (
            "async function verify() { expect(field).toHaveValue('claude'); }",
            "await verify();",
            True,
        ),
        (
            "function verify() { cy.get('main').should('be.visible'); }",
            "verify();",
            True,
        ),
        ("", "cy.get('main').find('article').should('be.visible');", True),
        ("", "fake.get('main').should('be.visible');", False),
        ("", "const cy = fake; cy.get('main').should('be.visible');", False),
        ("", """const text = "cy.get('main').should('be.visible')";""", False),
        ("function verify() { cy.get('main'); }", "verify();", False),
        (
            "function verify() { expect(1).toBe(1); }",
            "const verify = other; verify();",
            False,
        ),
        ("", "cy.get('main').should(() => {});", False),
    ],
)
def test_direct_and_helper_assertions_require_an_asserting_call(helper, body, passes):
    source = helper + "\nit('visible', async () => { " + body + " });"
    errors = check_test_assertions(source, "page.cy.ts")
    assert [error.code.value for error in errors] == ([] if passes else ["E210"])


def test_named_registration_text_inside_comments_and_strings_is_ignored():
    source = """// it('comment', callback);
const fixture = `it('fixture', callback);`;
function empty() {}
it('real', empty);
"""
    assert [
        error.message for error in check_test_assertions(source, "sample.test.ts")
    ] == ["Test 'real' has no assertions in sample.test.ts"]


@pytest.mark.parametrize(
    "declaration, matcher, call, valid",
    [
        ("async", "expect(1).toBe(1)", "return verify();", True),
        ("", "return expect(promise).resolves.toBe(1)", "verify();", False),
        ("", "return expect(promise).resolves.toBe(1)", "return verify();", True),
    ],
)
def test_helper_promise_must_be_observed(declaration, matcher, call, valid):
    source = f"{declaration} function verify() {{ {matcher}; }}\nit('value', () => {{ {call} }});"
    assert [
        error.code.value for error in check_test_assertions(source, "sample.test.ts")
    ] == ([] if valid else ["E210"])


@pytest.mark.parametrize(
    "declaration",
    [
        "const check = () => { expect(1).toBe(1); };",
        "export const check = () => expect(1).toBe(1);",
        "function check() { compare(); }",
        "const check = () => compare();",
    ],
)
def test_named_callbacks_use_the_same_local_assertions_as_inline_callbacks(declaration):
    source = f"function compare() {{ expect(1).toBe(1); }}\n{declaration}\nit('valid', check, 5000);\nfunction empty() {{}}\nit('missing', empty, timeout);"
    errors = check_test_assertions(source, "timeout.test.ts")
    assert [(error.message, error.location.line) for error in errors] == [
        ("Test 'missing' has no assertions in timeout.test.ts", 5)
    ]


@pytest.mark.parametrize("receiver, expected", [("cy", []), ("client", ["E210"])])
@pytest.mark.parametrize("helper", [False, True])
def test_cypress_string_assertion_can_precede_another_command(
    receiver, expected, helper
):
    chain = f"{receiver}.get('main').should('be.visible').click();"
    source = (
        f"function verify() {{ {chain} }}\nit('visible', () => {{ verify(); }});"
        if helper
        else f"it('visible', () => {{ {chain} }});"
    )
    assert [
        error.code.value for error in check_test_assertions(source, "page.cy.ts")
    ] == expected


@pytest.mark.parametrize("name", ["assertInput", "checkInput"])
def test_same_file_helper_name_cannot_supply_its_own_assertion(name):
    source = f"""
async function {name}() {{ expect(1).toBe(1); }}
it('detached', () => {{ {name}(); }});
it('observed', async () => {{ await {name}(); }});
"""
    assert [
        error.message for error in check_test_assertions(source, "form.test.ts")
    ] == ["Test 'detached' has no assertions in form.test.ts"]


def test_comments_between_named_callback_arguments_preserve_registration_boundaries():
    source = """function empty() {}
it(/* label */ 'missing' /* end label */,
   /* shared callback */ empty /* end callback */, 5000);
it('also missing', empty);
"""
    assert [
        (e.message, e.location.line)
        for e in check_test_assertions(source, "form.test.ts")
    ] == [
        ("Test 'missing' has no assertions in form.test.ts", 2),
        ("Test 'also missing' has no assertions in form.test.ts", 4),
    ]


def test_named_callback_lookup_uses_lexical_scope_in_braced_and_unbraced_registrations():
    source = """function empty() { render(); }
function checked() { expect(1).toBe(1); }
if (enabled) it('unbraced', empty);
if (enabled) { it('braced', empty); }
if (enabled) it('valid', checked);
"""
    assert [e.message for e in check_test_assertions(source, "sample.test.ts")] == [
        "Test 'unbraced' has no assertions in sample.test.ts",
        "Test 'braced' has no assertions in sample.test.ts",
    ]


@pytest.mark.parametrize(
    "setup", ["const assertInput = () => {};", "const assertInput = other;"]
)
def test_local_assertion_like_names_need_asserting_behavior(setup):
    source = (
        "import { assert as libraryAssert } from 'chai';\n"
        "function assertInput() { expect(1).toBe(1); }\n"
        f"it('empty', () => {{ {setup} assertInput(); }});\n"
        "it('library', () => { libraryAssert(true); });"
    )
    assert [e.message for e in check_test_assertions(source, "sample.test.ts")] == [
        "Test 'empty' has no assertions in sample.test.ts"
    ]


def test_destructured_local_binding_name_does_not_supply_its_own_assertion():
    source = """const helpers = { assertInput() {} };
it('empty', () => { const { assertInput } = helpers; assertInput(); });"""
    assert [e.message for e in check_test_assertions(source, "sample.test.ts")] == [
        "Test 'empty' has no assertions in sample.test.ts"
    ]


@pytest.mark.parametrize(
    "callback",
    [
        "() => { cy.get('main').should('be.visible'); }",
        "() => { checkVisible(); }",
    ],
)
def test_inline_asserting_callbacks_follow_unbraced_registration_scope(callback):
    source = f"""function checkVisible() {{ expect(1).toBe(1); }}
if (enabled) it('visible', {callback});"""
    assert check_test_assertions(source, "sample.test.ts") == []


@pytest.mark.parametrize(
    "namespace,name,body",
    [
        ("chai", "assert", "chai.assert.equal(1, 1)"),
        ("vitest", "expect", "vitest.expect(1).toBe(1)"),
    ],
)
def test_direct_namespace_assertions_are_independent_of_similarly_named_locals(
    namespace, name, body
):
    source = f"import * as {namespace} from '{namespace}';\nconst {name} = 1;\nit('valid', () => {{ {body}; }});"
    assert check_test_assertions(source, "sample.test.ts") == []


@pytest.mark.parametrize(
    "binding,assertion",
    [
        ("const assert = require('node:assert/strict');", "assert.equal(1, 1);"),
        ("const { expect } = require('chai');", "expect(1).to.equal(1);"),
        ("const assert = require('chai').assert;", "assert.equal(1, 1);"),
    ],
)
@pytest.mark.parametrize("inside", [False, True])
def test_commonjs_assertion_bindings_remain_direct_markers(binding, assertion, inside):
    source = (
        f"it('valid', () => {{ {binding} {assertion} }});"
        if inside
        else f"{binding}\nit('valid', () => {{ {assertion} }});"
    )
    assert check_test_assertions(source, "sample.test.js") == []


@pytest.mark.parametrize(
    "body",
    [
        "expect(screen.getByText('ready')).toBeInTheDocument();",
        "expect(screen.queryByText('empty')).not.toBeInTheDocument();",
        "await waitFor(() => { expect(screen.getByText('ready')).toBeInTheDocument(); });",
    ],
)
def test_named_registration_uses_the_same_test_body_assertions_as_inline(body):
    source = f"async function check() {{ {body} }}\nit('named', check);\nit('inline', async () => {{ {body} }});"
    assert check_test_assertions(source, "settings.test.ts") == []


@pytest.mark.parametrize(
    "body",
    [
        "const text = 'expect(1).toBeInTheDocument()';",
        "// expect(1).toBeInTheDocument()\n",
        "expect(1);",
    ],
)
def test_named_callback_needs_an_assertion_call(body):
    source = f"function empty() {{ {body} }}\nit('empty', empty);"
    assert [e.message for e in check_test_assertions(source, "settings.test.ts")] == [
        "Test 'empty' has no assertions in settings.test.ts"
    ]
