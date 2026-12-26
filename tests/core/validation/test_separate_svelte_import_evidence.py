"""Source attribution through both validation gates, including missing creates."""

import json
import pytest
from maid_runner.core.validate import ValidationEngine, ValidationMode
from maid_runner.core.ts_module_paths import ts_file_to_module_path, resolve_ts_import
from maid_runner.core.result import ErrorCode

PLAIN = "src/math.ts"
STATE = "src/math.svelte.ts"
JS = "src/math.svelte.js"
COMP = "src/math.svelte"
SPEC = "../src/math"


def _put(root, name, text):
    f = root / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def _sources(root, *files):
    for name in files:
        body = "export function maximum(a:number,b:number):number{return Math.max(a,b)}"
        if name == COMP:
            body = '<script module lang="ts">' + body + "</script>"
        if name == JS:
            body = body.replace(":number", "")
        _put(root, name, body)


def _use(spec, binding="{maximum}", name="maximum"):
    return f"import {binding} from '{spec}'; it('example',()=>expect({name}(2,5)).toBe(5));"


def _check(
    root, targets, tests, mode=ValidationMode.BEHAVIORAL, *, chdir=True, edit=False
):
    read = []
    for i, source in enumerate(tests):
        name = f"tests/case{i}.test.ts"
        if not (root / name).exists() or (root / name).read_text() != source:
            _put(root, name, source)
        read.append(name)
    fn = dict(
        kind="function",
        name="maximum",
        args=[dict(name=n, type="number") for n in "ab"],
        returns="number",
    )
    doc = dict(
        schema="2",
        type="feature",
        goal="Check maximum",
        files=dict(create=[dict(path=f, artifacts=[fn]) for f in targets], read=read),
        validate=["npx vitest run " + " ".join(read)],
    )
    if edit:
        doc["files"]["edit"] = doc["files"].pop("create")
    file = _put(root, "manifests/m.manifest.yaml", json.dumps(doc))
    with pytest.MonkeyPatch.context() as mp:
        if chdir:
            mp.chdir(root)
        result = ValidationEngine(project_root=root).validate(file, mode=mode)
    missing = {
        e.location.file
        for e in result.errors
        if e.code == ErrorCode.ARTIFACT_NOT_USED_IN_TESTS
    }
    assert missing or result.success, result.errors
    return missing


def test_component_and_state_imports_do_not_cover_the_plain_typescript_sibling(
    tmp_path,
):
    _sources(tmp_path, PLAIN, STATE, COMP, JS)
    for extension in (".svelte", ".svelte.ts", ".svelte.js"):
        assert _check(tmp_path, [PLAIN], [_use(SPEC + extension)]) == {PLAIN}
    for extension in (".ts", ".js", ""):
        assert not _check(tmp_path, [PLAIN], [_use(SPEC + extension)])

    project = tmp_path / "module-vs-instance"
    _sources(project, PLAIN, COMP)
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        _sources(project, COMP)
        assert _check(
            project, [PLAIN, COMP], [_use(SPEC + ".svelte")], mode, edit=True
        ) == {PLAIN}
        for attribute in ("module", 'context="module"'):
            _put(
                project,
                COMP,
                f"""<script {attribute} lang="ts">export {{maximum}} from './math.ts';</script>
<script lang="ts">export function maximum(a:number,b:number):number{{return a*b}}</script>""",
            )
            for binding, call in (
                ("{maximum}", "maximum"),
                ("{maximum as best}", "best"),
                ("* as api", "api.maximum"),
            ):
                assert _check(
                    project,
                    [PLAIN, COMP],
                    [_use(SPEC + ".svelte", binding, call)],
                    mode,
                    edit=True,
                ) == {COMP}


def test_typescript_import_does_not_cover_a_svelte_component_or_state_module(tmp_path):
    for n, other in enumerate((COMP, STATE, JS)):
        root = tmp_path / str(n)
        _sources(root, PLAIN, other)
        for extension in (".ts", ".js", ""):
            assert _check(root, [other], [_use(SPEC + extension)]) == {other}
        assert not _check(root, [other], [_use(SPEC + ".svelte")])

    root = tmp_path / "component-default"
    _sources(root, COMP, PLAIN)
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(
            root, [COMP, PLAIN], [_use(SPEC + ".svelte", "maximum")], mode
        ) == {COMP, PLAIN}


def test_unique_component_and_state_imports_preserve_public_module_identity(tmp_path):
    component = tmp_path / "props"
    _put(
        component,
        "src/Card.svelte",
        '<script lang="ts">let { title }: { title:string } = $props();</script>',
    )
    _put(component, "src/Card.ts", "export const x=1")
    test = "tests/card.test.ts"
    _put(
        component,
        test,
        "import Card from '../src/Card.svelte';it('title',()=>{const title='A';expect(Card).toBeDefined();expect(title).toBe('A')})",
    )
    doc = dict(
        schema="2",
        type="feature",
        goal="Props",
        files=dict(
            edit=[
                dict(
                    path="src/Card.svelte",
                    artifacts=[
                        dict(
                            kind="function",
                            name="Card",
                            returns="Svelte component instance",
                        ),
                        dict(kind="attribute", name="title", of="Card", type="string"),
                    ],
                )
            ],
            read=[test],
        ),
        validate=["vitest run " + test],
    )
    plan = _put(component, "manifests/card.manifest.yaml", json.dumps(doc))
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(component)
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert (
                ValidationEngine(project_root=component)
                .validate(plan, mode=mode)
                .success
            )
    for n, name in enumerate((STATE, COMP, JS)):
        root = tmp_path / str(n)
        _sources(root, name)
        assert (
            ts_file_to_module_path(name, root)
            == resolve_ts_import(SPEC + ".svelte", "tests/case0", root)
            == "src/math"
        )
        assert not _check(root, [name], [_use(SPEC + ".svelte")])

    methods = tmp_path / "static"
    _put(
        methods,
        PLAIN,
        "export class MathTools { static maximum(a:number,b:number):number{return Math.max(a,b)} }",
    )
    _sources(methods, STATE)
    _put(methods, test, _use(SPEC + ".ts", "{MathTools as Tool}", "Tool.maximum"))
    doc["files"]["edit"] = [
        dict(
            path=PLAIN,
            artifacts=[
                dict(
                    kind="method",
                    name="maximum",
                    of="MathTools",
                    args=[dict(name=n, type="number") for n in "ab"],
                    returns="number",
                )
            ],
        )
    ]
    plan = _put(methods, "manifests/method.manifest.yaml", json.dumps(doc))
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert ValidationEngine(project_root=methods).validate(plan, mode=mode).success

    klass = (methods / PLAIN).read_text()
    _put(methods, STATE, klass)
    doc["files"]["edit"].append(dict(doc["files"]["edit"][0], path=STATE))
    plan.write_text(json.dumps(doc))
    for link in (
        "export {MathTools} from './math.svelte.ts';",
        "export * from './math.svelte.ts';",
        "export {MathTools};",
    ):
        _put(
            methods,
            PLAIN,
            klass.replace("export class", "export default class") + ";" + link,
        )
        for binding, call in (
            ("{MathTools}", "MathTools.maximum"),
            ("* as pkg", "pkg.MathTools.maximum"),
            ("MathTools", "MathTools.maximum"),
        ):
            _put(methods, test, _use(SPEC + ".ts", binding, call))
            for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
                result = ValidationEngine(project_root=methods).validate(
                    plan, mode=mode
                )
                missing = {
                    e.location.file
                    for e in result.errors
                    if e.code == ErrorCode.ARTIFACT_NOT_USED_IN_TESTS
                }
                assert missing == (
                    {PLAIN} if binding != "MathTools" and "from" in link else {STATE}
                )


def test_a_single_ambiguous_reference_cannot_cover_two_declared_creates(tmp_path):
    for plain, state in (
        (PLAIN, r"src\math.svelte.ts"),
        (r"src\math.ts", STATE),
        (PLAIN, "./" + STATE),
        ("./" + PLAIN, STATE),
        ("./" + PLAIN, "./" + STATE),
    ):
        assert _check(tmp_path, [plain, state], [_use(SPEC + ".ts")]) == {state}
        assert _check(tmp_path, [plain, state], [_use(SPEC + ".svelte.ts")]) == {plain}
    alias = tmp_path / "ordered"
    _sources(alias, "src/other.ts")
    _put(
        alias,
        "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"$entry": [STATE, "src/other.ts"]},
                }
            }
        ),
    )
    for phase in ("planned", "present"):
        if phase == "present":
            _sources(alias, PLAIN, STATE)
        assert _check(alias, [PLAIN, STATE, "src/other.ts"], [_use("$entry")]) == {
            PLAIN,
            "src/other.ts",
        }
    _sources(tmp_path, "src/a.ts", "src/b.ts")
    for suffix, module in ((".ts", "a"), (".svelte.ts", "b")):
        _put(tmp_path, "src/math" + suffix, "export {maximum} from './" + module + "';")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(
            tmp_path, ["src/a.ts", "src/b.ts"], [_use(SPEC + ".svelte.ts")], mode
        ) == {"src/a.ts"}
    (tmp_path / PLAIN).unlink()
    (tmp_path / STATE).unlink()
    assert _check(tmp_path, [PLAIN, STATE], [_use(SPEC + ".svelte")]) == {PLAIN}
    assert _check(tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts")]) == {STATE}
    _sources(tmp_path, PLAIN, COMP, STATE)
    assert _check(tmp_path, [COMP, STATE], [_use(SPEC + ".svelte")]) == {COMP, STATE}
    assert _check(tmp_path, [COMP, STATE], [_use(SPEC + ".svelte.ts")]) == {COMP}


def test_alias_namespace_and_barrel_collisions_require_the_actual_target(tmp_path):
    _sources(tmp_path, PLAIN, STATE)
    _put(
        tmp_path,
        "tsconfig.json",
        json.dumps(
            {"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["src/*"]}}}
        ),
    )
    fallback = tmp_path / "fallback"
    _sources(fallback, PLAIN, STATE)
    _put(
        fallback,
        "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"*": ["types/*"]}}}),
    )
    for spec, missing in (
        ("src/math.ts", STATE),
        ("src/math", STATE),
        ("src/math.svelte", PLAIN),
    ):
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert _check(fallback, [PLAIN, STATE], [_use(spec)], mode) == {missing}
    _put(
        fallback,
        "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"$lib/*": ["../missing/*", "src/*"]},
                }
            }
        ),
    )
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(
            fallback, [PLAIN, STATE], [_use("$lib/math.svelte.ts")], mode
        ) == {PLAIN}
    _put(tmp_path, "missing/math.ts", "export const maximum=Math.min")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        for suffix in (".svelte.ts", ".svelte.js", ".svelte"):
            assert _check(
                fallback, [PLAIN, STATE], [_use("$lib/math" + suffix)], mode
            ) == {PLAIN}
        assert _check(fallback, [PLAIN, STATE], [_use("$lib/math.ts")], mode) == {
            PLAIN,
            STATE,
        }
    _put(tmp_path, "missing/math.svelte.ts", "export const maximum=Math.min")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(
            fallback, [PLAIN, STATE], [_use("$lib/math.svelte.ts")], mode
        ) == {PLAIN, STATE}
    local = tmp_path / "ordered-local"
    _sources(local, "fallback/math.ts", PLAIN, STATE)
    _put(
        local,
        "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"$lib/*": ["fallback/*", "src/*"]},
                }
            }
        ),
    )
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        for suffix in (".svelte.ts", ".svelte", ".svelte.js"):
            for files in (["fallback/math.ts"], ["fallback/math.ts", STATE]):
                assert _check(local, files, [_use("$lib/math" + suffix)], mode) == {
                    "fallback/math.ts"
                }
        assert _check(
            local, ["fallback/math.ts", STATE], [_use("$lib/math.ts")], mode
        ) == {STATE}
    for suffix, target, wrong in ((".ts", PLAIN, STATE), (".svelte", STATE, PLAIN)):
        for body in (
            _use("$lib/math" + suffix, "{maximum as best}", "best"),
            _use(SPEC + suffix, "* as math", "math.maximum"),
        ):
            assert _check(tmp_path, [PLAIN, STATE], [body]) == {wrong}
        _put(
            tmp_path,
            "src/index.ts",
            f"export {{maximum as best}} from './math{suffix}';",
        )
        assert _check(
            tmp_path, [PLAIN, STATE], [_use("../src/index", "{best}", "best")]
        ) == {wrong}

    _put(tmp_path, "src/index.ts", "export * from './math.svelte.ts';")
    assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")]) == {PLAIN}
    assert _check(tmp_path, [PLAIN, STATE], [_use(SPEC + ".svelte.js")]) == {PLAIN}

    _put(
        tmp_path,
        "src/index.ts",
        "export * from './math.svelte.ts'; export const version=1;",
    )
    assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")]) == {PLAIN}
    for shadow in (
        "const local=()=>4;export {local as maximum};",
        "import {maximum} from './math.ts'; export {maximum};",
    ):
        _put(tmp_path, "src/index.ts", "export * from './math.svelte.ts';" + shadow)
        assert _check(tmp_path, [STATE], [_use("../src/index")]) == {STATE}

    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        _put(tmp_path, "src/index.ts", "export * as math from './math.svelte.ts';")
        assert _check(
            tmp_path,
            [PLAIN, STATE],
            [_use("../src", "* as pkg", "pkg.math.maximum")],
            mode,
        ) == {PLAIN}
        star = "export * from './math.svelte.ts';"
        _put(
            tmp_path,
            "src/index.ts",
            star + "export {maximum as default} from './math.ts';",
        )
        assert _check(
            tmp_path, [PLAIN, STATE], [_use("../src/index", "maximum")], mode
        ) == {STATE}
        assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")], mode) == {PLAIN}
        for shadow in (
            "import * as plain from './math.ts';export const {maximum}=plain;",
            "export * as maximum from './math.ts';",
        ):
            _put(tmp_path, "src/index.ts", star + shadow)
            assert _check(tmp_path, [STATE], [_use("../src/index")], mode) == {STATE}

        _put(
            tmp_path,
            "src/index.ts",
            "export * as math from './math.svelte.ts'; export * from './math.ts';",
        )
        for binding, call in (
            ("{math}", "math.maximum"),
            ("{math as other}", "other.maximum"),
            ("* as maximum", "maximum.math.maximum"),
        ):
            assert _check(
                tmp_path, [PLAIN, STATE], [_use("../src/index", binding, call)], mode
            ) == {PLAIN}
        _put(tmp_path, "src/index.ts", star + "export default 2;")
        assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")], mode) == {PLAIN}

    for erased in ("export type {maximum}", "export {type maximum}"):
        _put(
            tmp_path,
            "src/index.ts",
            erased + " from './math.svelte.ts';export * from './math.ts';",
        )
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")], mode) == {
                STATE
            }

    for shadow in (
        r"export {maximum as m\u0061ximum} from './math.ts';",
        r"export const m\u0061ximum=1;",
        "export * as 'maximum' from './math.ts';",
    ):
        _put(tmp_path, "src/index.ts", "export * from './math.svelte.ts';" + shadow)
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert STATE in _check(
                tmp_path, [PLAIN, STATE], [_use("../src/index")], mode
            )

    _put(tmp_path, "src/other.ts", "export const unrelated=1;")
    for form in (
        "export * from './math.svelte';export * from './other';",
        "export {maximum as 'maximum'} from './math.svelte';",
        "export * from './math.svelte';export * from './math.svelte.ts';",
    ):
        _put(tmp_path, "src/index.ts", form)
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")], mode) == {
                PLAIN
            }
    for other in ("export default 42;", "const unrelated=1; export {unrelated};"):
        _put(tmp_path, "src/other.ts", other)
        _put(
            tmp_path,
            "src/index.ts",
            "export * from './math.svelte';export * from './other';",
        )
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")], mode) == {
                PLAIN
            }
    _put(
        tmp_path,
        "src/index.ts",
        "export * from './math.svelte';export * from './math.ts';",
    )
    assert _check(tmp_path, [PLAIN, STATE], [_use("../src/index")]) == {PLAIN, STATE}

    with (tmp_path / PLAIN).open("a") as f:
        f.write("\nexport {maximum as default} from './math.svelte.ts';")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        for alias in ("maximum", "other"):
            assert _check(
                tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts", alias, alias)], mode
            ) == {PLAIN}
        assert _check(tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts")], mode) == {STATE}

    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        _put(
            tmp_path,
            "src/index.ts",
            "export {maximum as other} from './math.svelte.ts'; export {maximum} from './math.ts';",
        )
        assert _check(
            tmp_path,
            [PLAIN, STATE],
            [_use("../src/index", '{ "other" as maximum }')],
            mode,
        ) == {PLAIN}
        escaped = r"../src/math\u002esvelte.ts"
        _put(tmp_path, "src/index.ts", r"export {maximum} from './math\u002esvelte.ts'")
        for spec in (escaped, "../src/index"):
            assert PLAIN in _check(tmp_path, [PLAIN, STATE], [_use(spec)], mode)

    for link in ("{maximum}", "*"):
        _put(
            tmp_path,
            PLAIN,
            "export default function maximum(a:number,b:number):number{return Math.min(a,b)}; export "
            + link
            + " from './math.svelte.ts';",
        )
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            for body in (
                _use(SPEC + ".ts"),
                _use(SPEC + ".ts", "* as methods", "methods.maximum"),
            ):
                assert _check(tmp_path, [PLAIN, STATE], [body], mode) == {PLAIN}
            assert _check(
                tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts", "maximum")], mode
            ) == {STATE}

    default = "export default function maximum(a:number,b:number):number{return Math.min(a,b)};"
    _put(tmp_path, PLAIN, default + " export {maximum};")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        for body in (
            _use(SPEC + ".ts"),
            _use(SPEC + ".ts", "* as methods", "methods.maximum"),
        ):
            assert _check(tmp_path, [PLAIN, STATE], [body], mode) == {STATE}

    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        _put(tmp_path, PLAIN, default + "export * as maximum from './math.svelte.ts';")
        for binding, call in (
            ("{maximum}", "maximum.maximum"),
            ("* as pkg", "pkg.maximum.maximum"),
        ):
            assert _check(
                tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts", binding, call)], mode
            ) == {PLAIN}
        _sources(tmp_path, "src/other.ts")
        for masked in (
            "import {maximum as best} from './math.svelte.ts';type best=number;export {best as maximum};",
            "import {maximum as best} from './math.svelte.ts';interface best {} export {best as maximum};",
            "import {maximum as best} from './math.svelte.ts';export {best as maximum};",
            "export * from './math.svelte.ts';export * from './other';",
            r"export {maximum} from './math\u002esvelte.ts'",
        ):
            _put(tmp_path, PLAIN, default + masked)
            assert PLAIN in _check(tmp_path, [PLAIN, STATE], [_use(SPEC + ".ts")], mode)


def test_name_only_fallback_cannot_repair_a_wrong_import_but_a_correct_reference_can(
    tmp_path,
):
    _sources(tmp_path, PLAIN, STATE)
    for config in (None, {"paths": None}):
        _put(tmp_path, "tsconfig.json", json.dumps(dict(compilerOptions=config)))
        for spec in ("../../shared/helpers", "outside"):
            extra = (
                "import {other} from '"
                + spec
                + "';it('other',()=>expect(other()).toBe(2));"
            )
            assert not _check(tmp_path, [PLAIN], [_use(SPEC + ".ts") + extra])
    wrong = _use(SPEC + ".svelte")
    incidental = "it('unrelated',()=>expect(maximum(1,2)).toBe(2))"
    assert _check(tmp_path, [PLAIN], [wrong, incidental]) == {PLAIN}
    assert not _check(tmp_path, [PLAIN], [wrong, _use(SPEC + ".ts")])

    _put(tmp_path, PLAIN, "export {maximum} from './math.svelte.ts';")
    assert not _check(tmp_path, [STATE], [_use(SPEC + ".ts")])


def test_warm_validation_rechecks_siblings_retargets_and_project_roots(tmp_path):
    root = tmp_path / "a"
    _sources(root, STATE)
    tests = [_use(SPEC + ".svelte")]
    assert not _check(root, [STATE], tests)
    _sources(root, COMP)
    assert _check(root, [STATE], tests) == {STATE}
    (root / COMP).unlink()
    assert not _check(root, [STATE], tests)
    for folder in ("a", "b"):
        r = tmp_path / folder
        _sources(r, PLAIN, STATE)
        for suffix, wrong in ((".svelte", PLAIN), (".ts", STATE)):
            _put(
                r,
                "tsconfig.json",
                json.dumps(
                    {
                        "compilerOptions": {
                            "baseUrl": ".",
                            "paths": {"$entry": ["src/math" + suffix]},
                        }
                    }
                ),
            )
            assert _check(r, [PLAIN, STATE], [_use("$entry")]) == {wrong}

    _sources(root, "src/a.ts", "src/b.ts")
    _put(root, PLAIN, "export {maximum} from './a';")
    _put(root, STATE, "export {maximum} from './b';")
    _put(
        root,
        "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"$entry": ["src/math.svelte.ts"]},
                }
            }
        ),
    )
    assert _check(root, ["src/a.ts", "src/b.ts"], [_use("$entry")], chdir=False) == {
        "src/a.ts"
    }

    other = tmp_path / "different-project"
    _sources(other, "src/a.ts", "src/b.ts")
    _put(
        other,
        "tsconfig.json",
        json.dumps(
            {"compilerOptions": {"baseUrl": ".", "paths": {"$entry": ["src/a.ts"]}}}
        ),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(other)
        for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
            assert _check(
                root, ["src/a.ts", "src/b.ts"], [_use("$entry")], mode, chdir=False
            ) == {"src/a.ts"}

    _sources(root, "src/math/math.ts")
    _put(root, PLAIN, "export * as math from './math/math';")
    _put(root, STATE, "export * as math from './b';")
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(
            root,
            ["src/math/math.ts", "src/b.ts"],
            [_use(SPEC + ".svelte.ts", "* as pkg", "pkg.math.maximum")],
            mode,
        ) == {"src/math/math.ts"}


def test_implementation_coverage_and_behavioral_validation_agree_on_the_missing_owner(
    tmp_path,
):
    _sources(tmp_path, PLAIN, STATE)
    for mode in (ValidationMode.BEHAVIORAL, ValidationMode.IMPLEMENTATION):
        assert _check(tmp_path, [PLAIN], [_use(SPEC + ".svelte")], mode) == {PLAIN}
        assert not _check(tmp_path, [PLAIN], [_use(SPEC + ".ts")], mode)
