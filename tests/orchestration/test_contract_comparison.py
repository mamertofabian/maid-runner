"""Behavioral contract for comparing a child with its approved copy (136-03)."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError, replace

import pytest

DRAFT = "manifests/drafts/add-limit.manifest.yaml"
PROMOTED = "manifests/add-limit.manifest.yaml"
PROMOTED_AT = "2026-12-24T10:00:00Z"
SELF_CHECK = f"uv run maid validate {DRAFT} --mode behavioral"
NEW_TEST = "tests/test_limit.py"
TEST = {"kind": "test_function", "name": "test_limit_blocks_the_sixth_request"}
OTHER_TEST = {"kind": "test_function", "name": "test_limit_resets"}


def _contract():
    return {
        "schema": "2",
        "goal": "Add rate limiting",
        "type": "feature",
        "created": "2026-01-02T03:04:05Z",
        "description": "Refuse the sixth request in a minute.",
        "temptations": [{"risk": "Count in memory.", "instead": "Use the store."}],
        "metadata": {"priority": "high", "tags": ["api"]},
        "supersedes": ["old-limit"],
        "replaces_test_pins": [{"owner": "other", "path": "tests/test_pinned.py"}],
        "acceptance": {"tests": ["pytest tests/test_acceptance.py"]},
        "files": {
            "create": [
                {
                    "path": "src/limit.py",
                    "artifacts": [
                        {
                            "kind": "function",
                            "name": "allow",
                            "args": [{"name": "count", "type": "int"}],
                            "returns": "bool",
                        }
                    ],
                }
            ],
            "edit": [
                {
                    "path": "tests/test_api.py",
                    "artifacts": [{"kind": "test_function", "name": "test_api"}],
                }
            ],
            "scope": [{"path": "src/wiring.py", "reason": "Call the limiter."}],
            "delete": [{"path": "src/old_limit.py"}],
            "read": ["src/api.py"],
        },
        "validate": [SELF_CHECK, "docker exec app pytest tests/test_api.py"],
    }


def _context(**changes):
    from maid_runner.orchestration.contract_comparison import ChildContext

    context = ChildContext(
        draft_path=DRAFT,
        promoted_path=PROMOTED,
        promoted_created=None,
        base_paths=frozenset(
            {
                "src/api.py",
                "tests/test_api.py",
                "tests/test_pinned.py",
                "tests/test_existing.py",
                "tests/test_API_v2.py",
                "tests/helpers.py",
                "tests/conftest.py",
                "src/limits/test_runner.py",
                "pyproject.toml",
            }
        ),
        other_child_paths=frozenset(
            {"tests/test_second_child.py", "tests/test_THIRD_child.py"}
        ),
        driver_outcome=None,
    )
    return replace(context, **changes)


def _compare(change, **context):
    """Apply ``change`` to a copy of the contract and compare it."""
    from maid_runner.orchestration.contract_comparison import compare_contracts

    current = _contract()
    change(current)
    return compare_contracts(_contract(), current, _context(**context))


def _summary(changes):
    return [(change.location, change.permitted) for change in changes]


def _add_test_file(contract, path=NEW_TEST, **entry):
    contract["files"]["create"].append({"path": path, "artifacts": [TEST], **entry})


def test_unchanged_contract_has_no_changes_in_any_key_order():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    current = dict(reversed(_contract().items()))
    approved = _contract()

    assert compare_contracts(approved, current, _context()) == ()
    assert approved == _contract()


def test_change_reports_where_and_what_changed():
    from maid_runner.orchestration.contract_comparison import ContractChange

    def change(contract):
        contract["goal"] = "Add caching"
        del contract["description"]

    changes = _compare(change)
    assert [change.before for change in changes][1] == "Add rate limiting"
    assert [change.after for change in changes][1] == "Add caching"
    with pytest.raises(FrozenInstanceError):
        changes[0].permitted = True
    assert changes == (
        ContractChange(
            location="description",
            before="Refuse the sixth request in a minute.",
            after=None,
            permitted=False,
        ),
        ContractChange(
            location="goal",
            before="Add rate limiting",
            after="Add caching",
            permitted=False,
        ),
    )


def test_change_inside_a_section_shows_the_whole_entry_before_and_after():
    current = _contract()
    current["validate"].append("make test")
    current["metadata"]["priority"] = "low"
    current["files"]["read"] = []
    current["files"]["create"][0]["artifacts"][0]["returns"] = "int"
    _add_test_file(current)

    def change(contract):
        contract.clear()
        contract.update(current)

    old, new = _contract(), current
    assert [(item.location, item.before, item.after) for item in _compare(change)] == [
        (
            "files.create[src/limit.py]",
            old["files"]["create"][0],
            new["files"]["create"][0],
        ),
        (f"files.create[{NEW_TEST}]", None, new["files"]["create"][1]),
        ("files.read", ["src/api.py"], []),
        ("metadata", old["metadata"], new["metadata"]),
        ("validate", old["validate"], new["validate"]),
    ]


def _set(*path, value):
    def change(contract):
        target = contract
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value

    return change


def _drop(*path):
    def change(contract):
        target = contract
        for step in path[:-1]:
            target = target[step]
        del target[path[-1]]

    return change


NEEDS_APPROVAL = {
    "goal": (_set("goal", value="Other"), "goal"),
    "schema": (_set("schema", value="3"), "schema"),
    "type": (_set("type", value="fix"), "type"),
    "description": (_set("description", value="Refuse nothing."), "description"),
    "created without promotion": (
        _set("created", value="2026-05-05T00:00:00Z"),
        "created",
    ),
    "priority": (_set("metadata", "priority", value="low"), "metadata"),
    "new metadata": (_set("metadata", "status", value="draft"), "metadata"),
    "acceptance": (_drop("acceptance"), "acceptance"),
    "acceptance test": (
        _set("acceptance", "tests", value=["pytest tests/test_other.py"]),
        "acceptance",
    ),
    "supersedes": (_set("supersedes", value=["old-limit", "x"]), "supersedes"),
    "test pins": (_drop("replaces_test_pins"), "replaces_test_pins"),
    "unknown field": (_set("surprise", value=1), "surprise"),
    "unknown empty field": (_set("surprise", value=None), "surprise"),
    "removed artifacts": (
        _set("removed_artifacts", value=[{"kind": "class", "name": "A", "file": "a"}]),
        "removed_artifacts",
    ),
    "removed temptation": (_set("temptations", value=[]), "temptations"),
    "altered temptation": (
        _set("temptations", 0, "instead", value="Count in memory."),
        "temptations",
    ),
    "malformed temptations": (_set("temptations", value="none"), "temptations"),
    "removed read": (_set("files", "read", value=[]), "files.read"),
    "scope": (_drop("files", "scope"), "files.scope"),
    "new scope": (
        _set("files", "scope", 0, "path", value="src/other.py"),
        "files.scope",
    ),
    "delete": (_set("files", "delete", value=[]), "files.delete"),
    "snapshot": (_set("files", "snapshot", value=[]), "files.snapshot"),
    "unknown file section": (_set("files", "move", value=[]), "files.move"),
    "no files": (_drop("files"), "files"),
    "malformed files": (_set("files", value=[]), "files"),
    "malformed create": (_set("files", "create", value="src/limit.py"), "files.create"),
    "malformed entry": (
        _set("files", "create", value=["src/limit.py"]),
        "files.create",
    ),
    "production signature": (
        _set("files", "create", 0, "artifacts", 0, "returns", value="int"),
        "files.create[src/limit.py]",
    ),
    "production argument type": (
        _set(*("files", "create", 0, "artifacts", 0, "args", 0, "type"), value="float"),
        "files.create[src/limit.py]",
    ),
    "required import": (
        _set("files", "create", 0, "imports", value=["os"]),
        "files.create[src/limit.py]",
    ),
    "edited entry status": (
        _set("files", "edit", 0, "status", value="absent"),
        "files.edit[tests/test_api.py]",
    ),
    "removed production file": (
        _set("files", "create", value=[]),
        "files.create[src/limit.py]",
    ),
    "removed test": (
        _set("files", "edit", 0, "artifacts", value=[OTHER_TEST]),
        "files.edit[tests/test_api.py]",
    ),
    "removed command": (_set("validate", value=[SELF_CHECK]), "validate"),
    "altered command": (
        _set("validate", 1, value="docker exec app pytest tests/test_api.py -x"),
        "validate",
    ),
    "swapped commands": (
        _set("validate", value=list(reversed(_contract()["validate"]))),
        "validate",
    ),
    "outcome not written by the driver": (
        _set("outcome", value={"status": "completed", "summary": "Done."}),
        "outcome",
    ),
}


@pytest.mark.parametrize("name", NEEDS_APPROVAL)
def test_every_other_change_needs_approval(name):
    change, location = NEEDS_APPROVAL[name]
    assert _summary(_compare(change)) == [(location, False)]


def test_values_of_another_type_are_changes():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    for before, after in [(1, True), (1, 1.0), (1, "1"), (None, False), ([], {})]:
        changes = compare_contracts(
            {**_contract(), "extra": before},
            {**_contract(), "extra": after},
            _context(),
        )
        assert _summary(changes) == [("extra", False)], (before, after)


def test_reading_more_files_and_naming_more_temptations_is_permitted():
    def change(contract):
        contract["files"]["read"].insert(0, "src/store.py")
        contract["temptations"].append({"risk": "Skip it.", "instead": "Do it."})

    assert _summary(_compare(change)) == [("files.read", True), ("temptations", True)]


def test_reordered_reads_and_temptations_need_approval():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    approved["files"]["read"].append("src/store.py")
    approved["temptations"].append({"risk": "Skip it.", "instead": "Do it."})
    current = copy.deepcopy(approved)
    current["files"]["read"].reverse()
    current["temptations"].reverse()

    assert _summary(compare_contracts(approved, current, _context())) == [
        ("files.read", False),
        ("temptations", False),
    ]


@pytest.mark.parametrize("section", ["create", "edit"])
def test_section_that_changes_without_a_changed_entry_needs_approval(section):
    from maid_runner.orchestration.contract_comparison import compare_contracts

    entry = {"path": "src/a.py", "artifacts": []}
    pairs = [
        (
            [entry, {**entry, "path": "src/b.py"}],
            [{**entry, "path": "src/b.py"}, entry],
        ),
        ([], None),
        (None, []),
    ]
    for before, after in pairs:
        contracts = []
        for value in (before, after):
            contract = _contract()
            contract["files"][section] = value
            contracts.append(contract)
        assert _summary(compare_contracts(*contracts, _context())) == [
            (f"files.{section}", False)
        ]
    absent = _contract()
    del absent["files"][section]
    assert _summary(compare_contracts(absent, contracts[1], _context())) == [
        (f"files.{section}", False)
    ]


def test_added_test_file_does_not_hide_reordered_entries():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    approved["files"]["create"].append({"path": "src/b.py", "artifacts": []})
    current = copy.deepcopy(approved)
    current["files"]["create"].reverse()
    _add_test_file(current)

    assert _summary(compare_contracts(approved, current, _context())) == [
        ("files.create", False)
    ]


def test_copy_approved_again_after_promotion_is_compared_as_it_is():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    _promoted(approved)
    approved["metadata"]["status"] = "archived"
    current = copy.deepcopy(approved)

    assert compare_contracts(approved, current, _context()) == ()
    del current["metadata"]["status"]
    assert _summary(compare_contracts(approved, current, _context())) == [
        ("metadata", False)
    ]


def test_first_read_entry_and_temptation_are_permitted():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    del approved["files"]["read"], approved["temptations"]

    assert _summary(compare_contracts(approved, _contract(), _context())) == [
        ("files.read", True),
        ("temptations", True),
    ]


@pytest.mark.parametrize(
    "path",
    ["packages/@scope/api/tests/test_limit.py", "tests/a-b+c/test_limité.py"],
)
def test_ordinary_unusual_names_are_permitted(path):
    def change(contract):
        _add_test_file(contract, path=path)
        contract["validate"].append(f"pytest {path}")

    assert _summary(_compare(change)) == [
        (f"files.create[{path}]", True),
        ("validate", True),
    ]


def test_tests_may_be_added_to_new_and_declared_test_files():
    def change(contract):
        _add_test_file(contract)
        contract["files"]["edit"][0]["artifacts"].append(OTHER_TEST)

    assert _summary(_compare(change)) == [
        (f"files.create[{NEW_TEST}]", True),
        ("files.edit[tests/test_api.py]", True),
    ]


def test_added_test_does_not_hide_another_change_to_the_file():
    def change(contract):
        entry = contract["files"]["edit"][0]
        entry["artifacts"].append(OTHER_TEST)
        entry["imports"] = ["src.limit"]

    assert _summary(_compare(change)) == [("files.edit[tests/test_api.py]", False)]


def test_first_created_file_may_be_a_test():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved, current = _contract(), _contract()
    del approved["files"]["create"]
    current["files"]["create"] = [{"path": NEW_TEST, "artifacts": [TEST]}]

    assert _summary(compare_contracts(approved, current, _context())) == [
        (f"files.create[{NEW_TEST}]", True)
    ]


def test_other_artifacts_and_replacements_in_a_test_file_need_approval():
    helper = {"kind": "function", "name": "make_client", "args": [], "returns": "str"}
    replacement = {**OTHER_TEST, "replaces": "other"}
    for artifacts in ([helper], [TEST, helper], [replacement], [], "test_limit"):

        def change(contract):
            _add_test_file(contract, artifacts=artifacts)
            if isinstance(artifacts, list):
                contract["files"]["edit"][0]["artifacts"].extend(artifacts)

        assert not any(item.permitted for item in _compare(change)), artifacts


def test_test_added_to_a_production_file_needs_approval():
    def change(contract):
        contract["files"]["create"][0]["artifacts"].append(TEST)

    assert _summary(_compare(change)) == [("files.create[src/limit.py]", False)]


def test_new_test_file_with_anything_else_declared_needs_approval():
    for extra in ({"imports": ["src.limit"]}, {"status": "present"}):

        def change(contract):
            _add_test_file(contract, **extra)

        assert _summary(_compare(change)) == [(f"files.create[{NEW_TEST}]", False)]


def test_new_file_to_edit_needs_approval():
    def change(contract):
        contract["files"]["edit"].append({"path": NEW_TEST, "artifacts": [TEST]})

    assert _summary(_compare(change)) == [(f"files.edit[{NEW_TEST}]", False)]


def test_file_declared_twice_needs_approval():
    def change(contract):
        _add_test_file(contract)
        _add_test_file(contract)

    assert _summary(_compare(change)) == [("files.create", False)]


NOT_AN_OWN_NEW_TEST = [
    "tests/conftest.py",
    "tests/unit/conftest.py",
    "tests/limit_helpers.py",
    "pytest.ini",
    "src/limit_cache.py",
    # Present at the run base, also when only the letter case differs.
    "tests/test_existing.py",
    "Tests/test_existing.py",
    "tests/test_api_v2.py",
    # Declared by another child.
    "tests/test_second_child.py",
    "tests/test_third_child.py",
    # Not spelled as git spells it, or hidden from a reader.
    "./tests/test_limit.py",
    "tests//test_limit.py",
    "tests/test_limit.py/",
    "tests\\test_limit.py",
    "tests/a b/test_limit.py",
    "../tests/test_limit.py",
    "/tests/test_limit.py",
    "-x/test_limit.py",
    "@tests/test_limit.py",
    "~/test_limit.py",
    "tests/test_*.py",
    "tests/test_[a].py",
    "tests/test_{a,b}.py",
    "tests/test_a\u200b.py",
    ".git/hooks/test_limit.py",
    ".venv/test_limit.py",
    "web/.cache/test_limit.py",
    "web/node_modules/x/limit.test.js",
    "web/Node_Modules/x/limit.test.js",
    "venv/lib/test_limit.py",
    "lib/site-packages/x/test_limit.py",
]


@pytest.mark.parametrize("path", NOT_AN_OWN_NEW_TEST)
def test_new_file_that_is_not_an_own_new_test_needs_approval(path):
    def change(contract):
        _add_test_file(contract, path=path)

    assert _summary(_compare(change)) == [(f"files.create[{path}]", False)]


PERMITTED_COMMANDS = [
    *(
        f"{prefix}{runner} {NEW_TEST}"
        for prefix in ("", "uv run ", "poetry run ", "pdm run ")
        for runner in ("pytest", "python -m pytest", "python3 -m pytest")
    ),
    *(
        f"pytest {option} {NEW_TEST}"
        for option in (
            *("-v", "-vv", "--verbose", "-q", "-qq", "--quiet", "-ra"),
            *("--tb=short", "--tb=long", "--tb=line", "--tb=no"),
        )
    ),
    f"pytest {NEW_TEST}",
    f"python -m pytest {NEW_TEST} -v",
    f"uv run pytest {NEW_TEST} -q --tb=short",
    f"uv run python -m pytest {NEW_TEST} tests/test_api.py -vv",
    f"poetry run pytest -ra {NEW_TEST}",
    ["uv", "run", "pytest", NEW_TEST],
    # The person has seen this launcher in an approved command.
    f"docker exec app pytest {NEW_TEST}",
]


@pytest.mark.parametrize("command", PERMITTED_COMMANDS)
def test_plain_command_for_declared_tests_is_permitted(command):
    def change(contract):
        _add_test_file(contract)
        contract["validate"].insert(1, command)

    assert _summary(_compare(change)) == [
        (f"files.create[{NEW_TEST}]", True),
        ("validate", True),
    ]


def test_plain_javascript_test_commands_are_permitted():
    def change(contract):
        _add_test_file(contract, path="src/limit.test.ts")
        contract["validate"] += [
            "npx vitest run src/limit.test.ts",
            "pnpm exec vitest run src/limit.test.ts --reporter=verbose",
            "yarn vitest run --reporter=dot src/limit.test.ts",
            "npx jest src/limit.test.ts",
            "pnpm exec jest src/limit.test.ts",
            "yarn jest src/limit.test.ts --verbose",
        ]

    assert _summary(_compare(change)) == [
        ("files.create[src/limit.test.ts]", True),
        ("validate", True),
    ]


OTHER_COMMANDS = [
    # Selecting, skipping, collecting only, or changing what runs.
    f"pytest {NEW_TEST} -k sixth",
    f"pytest {NEW_TEST} -m slow",
    f"pytest {NEW_TEST} --deselect {NEW_TEST}::test_a",
    f"pytest {NEW_TEST} --ignore={NEW_TEST}",
    f"pytest {NEW_TEST} --collect-only",
    f"pytest {NEW_TEST} --co",
    f"pytest {NEW_TEST} -x",
    f"pytest {NEW_TEST} --lf",
    f"pytest {NEW_TEST} -p other_plugin",
    f"pytest {NEW_TEST} -c other.ini",
    f"pytest {NEW_TEST} -o addopts=-kfast",
    f"pytest {NEW_TEST} -vk sixth",
    f"pytest {NEW_TEST} -s",
    f"pytest {NEW_TEST} --maxfail=1",
    f"pytest {NEW_TEST} --noconftest",
    f"pytest {NEW_TEST} --rootdir=.",
    f"pytest {NEW_TEST} --basetemp=.",
    f"pytest {NEW_TEST} --import-mode=importlib",
    f"pytest {NEW_TEST} --junitxml=src/limit.py",
    f"pytest {NEW_TEST} --runxfail",
    f"pytest {NEW_TEST} --pyargs",
    f"pytest {NEW_TEST} --tb=other",
    f"pytest {NEW_TEST} --verbose=2",
    # Targets other than a declared test file.
    "pytest",
    "pytest -v",
    "pytest tests",
    "pytest tests/test_existing.py",
    "pytest tests/test_*.py",
    f"pytest {NEW_TEST}::test_limit_blocks_the_sixth_request",
    f"pytest ./{NEW_TEST}",
    f"pytest {NEW_TEST} src/limit.py",
    # Only read, not declared as a test of this child.
    f"pytest {NEW_TEST} tests/test_pinned.py",
    f"pytest {NEW_TEST} src/api.py",
    f"pytest @{NEW_TEST}",
    # Another launcher.
    f"/tmp/other/pytest {NEW_TEST}",
    f"PYTEST_ADDOPTS=-kfast pytest {NEW_TEST}",
    f"env -u HOME pytest {NEW_TEST}",
    f"uv run --with other pytest {NEW_TEST}",
    f"docker exec other pytest {NEW_TEST}",
    f"python -m unittest {NEW_TEST}",
    f"python3.12 -m pytest {NEW_TEST}",
    f"coverage run -m pytest {NEW_TEST}",
    f"uv run --no-sync pytest {NEW_TEST}",
    # Not a single known test command.
    f"pytest {NEW_TEST} && make clean",
    f"pytest {NEW_TEST} 'unclosed",
    f"uv run maid validate {DRAFT}",
    "make test",
    "",
    [],
    ["pytest", 1],
    {"run": f"pytest {NEW_TEST}"},
]


@pytest.mark.parametrize("command", OTHER_COMMANDS)
def test_any_other_added_command_needs_approval(command):
    def change(contract):
        _add_test_file(contract)
        contract["files"]["read"].append("tests/test_pinned.py")
        contract["validate"].append(command)

    assert _summary(_compare(change)) == [
        (f"files.create[{NEW_TEST}]", True),
        ("files.read", True),
        ("validate", False),
    ]


@pytest.mark.parametrize(
    "path", ["@tests/test_a.py", "-x/test_a.py", "tests/test_*.py"]
)
def test_command_cannot_target_a_name_that_means_something_to_the_runner(path):
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    _add_test_file(approved, path=path)
    current = copy.deepcopy(approved)
    current["validate"].append(f"pytest {path}")

    assert _summary(compare_contracts(approved, current, _context())) == [
        ("validate", False)
    ]


def test_command_cannot_target_a_test_file_without_declared_tests():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved = _contract()
    helper = {"kind": "class", "name": "Client"}
    _add_test_file(approved, artifacts=[helper])
    current = copy.deepcopy(approved)
    current["validate"].append(f"pytest {NEW_TEST}")

    assert _summary(compare_contracts(approved, current, _context())) == [
        ("validate", False)
    ]


def test_one_unknown_command_among_known_ones_needs_approval():
    def change(contract):
        _add_test_file(contract)
        contract["validate"] += [f"pytest {NEW_TEST}", "make test"]

    assert _summary(_compare(change))[-1] == ("validate", False)


def test_other_javascript_test_commands_need_approval():
    for command in (
        # Without "run", vitest waits for file changes.
        "npx vitest src/limit.test.ts",
        "npx vitest watch src/limit.test.ts",
        "npx vitest run",
        "npx vitest run src/limit.test.ts --reporter=./src/limit.js",
        "npx vitest run src/limit.test.ts -t sixth",
        "npx vitest run src/limit.test.ts --passWithNoTests",
        "npx jest src/limit.test.ts --config=other.js",
        "npx jest run src/limit.test.ts",
        "bunx vitest run src/limit.test.ts",
        "npx -p other vitest run src/limit.test.ts",
    ):

        def change(contract):
            _add_test_file(contract, path="src/limit.test.ts")
            contract["validate"].append(command)

        assert _summary(_compare(change))[-1] == ("validate", False), command


@pytest.mark.parametrize(
    "launcher",
    [
        "PYTEST_ADDOPTS=-kfast pytest",
        "env PYTEST_ADDOPTS=-kfast pytest",
        "docker exec -e PYTEST_ADDOPTS=-kfast app pytest",
        "docker exec app env PYTEST_ADDOPTS=-kfast pytest",
    ],
)
def test_approved_launcher_that_sets_a_variable_is_not_reused(launcher):
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved, current = _contract(), _contract()
    for contract in (approved, current):
        contract["validate"].append(f"{launcher} tests/test_api.py")
    current["validate"].append(f"{launcher} -v tests/test_api.py")

    assert _summary(compare_contracts(approved, current, _context())) == [
        ("validate", False)
    ]


def _promoted(contract):
    contract["created"] = PROMOTED_AT
    contract["validate"][0] = SELF_CHECK.replace(DRAFT, PROMOTED)


def test_changes_made_by_promotion_are_not_differences():
    assert _compare(_promoted, promoted_created=PROMOTED_AT) == ()


def test_promotion_changes_before_promotion_need_approval():
    assert _summary(_compare(_promoted)) == [("created", False), ("validate", False)]


def test_draft_path_left_after_promotion_needs_approval():
    def change(contract):
        contract["created"] = PROMOTED_AT

    assert _summary(_compare(change, promoted_created=PROMOTED_AT)) == [
        ("validate", False)
    ]


@pytest.mark.parametrize(
    "created", ["2026-01-03T00:00:00Z", "2027-01-01T00:00:00Z", None]
)
def test_any_other_time_than_the_one_promotion_wrote_needs_approval(created):
    def change(contract):
        _promoted(contract)
        contract["created"] = created

    changes = _compare(change, promoted_created=PROMOTED_AT)
    assert _summary(changes) == [("created", False)]


def test_time_written_by_promotion_is_accepted_even_if_the_draft_named_a_later_one():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    current = _contract()
    _promoted(current)
    context = _context(promoted_created=PROMOTED_AT)
    for created in ("2030-01-01T00:00:00Z", PROMOTED_AT, None):
        approved = {**_contract(), "created": created}
        if created is None:
            del approved["created"]
        assert compare_contracts(approved, current, context) == (), created


def test_malformed_command_is_compared_after_promotion_too():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    approved, current = _contract(), _contract()
    approved["validate"][1] = {"run": "make test"}
    _promoted(current)
    context = _context(promoted_created=PROMOTED_AT)
    for command, expected in (
        ({"run": "make test"}, []),
        ([], [("validate", False)]),
        (None, [("validate", False)]),
    ):
        current["validate"][1] = command
        changes = compare_contracts(approved, current, context)
        assert _summary(changes) == expected, command


def test_status_added_after_promotion_needs_approval():
    def change(contract):
        _promoted(contract)
        contract["metadata"]["status"] = "archived"

    changes = _compare(change, promoted_created=PROMOTED_AT)
    assert _summary(changes) == [("metadata", False)]


def test_added_command_and_other_changes_are_still_seen_after_promotion():
    def change(contract):
        _promoted(contract)
        _add_test_file(contract)
        contract["validate"].append(f"pytest {NEW_TEST}")
        contract["goal"] = "Other"

    assert _summary(_compare(change, promoted_created=PROMOTED_AT)) == [
        (f"files.create[{NEW_TEST}]", True),
        ("goal", False),
        ("validate", True),
    ]


@pytest.mark.parametrize(
    ("command", "metadata"),
    [
        (SELF_CHECK, {"priority": "high"}),
        (SELF_CHECK.split(), {"priority": "high", "status": "active"}),
        (SELF_CHECK, {"status": "draft"}),
        (SELF_CHECK, {"status": " Planning ", "priority": "high"}),
        (SELF_CHECK, {"status": "epic"}),
        (SELF_CHECK, {"status": "archive"}),
        (SELF_CHECK, {"status": "archived"}),
        (SELF_CHECK, {"status": "legacy"}),
    ],
)
def test_real_promotion_of_an_unchanged_draft_stays_approved(
    tmp_path, monkeypatch, command, metadata
):
    import yaml

    from maid_runner.cli.commands._main import main
    from maid_runner.orchestration.contract_comparison import (
        compare_contracts,
        read_contract,
    )

    contract = _contract()
    del contract["replaces_test_pins"], contract["supersedes"]
    contract["validate"][0] = command
    contract["metadata"] = metadata
    del contract["created"]
    draft = tmp_path / DRAFT
    draft.parent.mkdir(parents=True)
    draft.write_text(yaml.safe_dump(contract), encoding="utf-8")
    approved = read_contract(draft)
    monkeypatch.chdir(tmp_path)

    assert main(["manifest", "promote", DRAFT]) == 0
    current = read_contract(tmp_path / PROMOTED)

    assert current != approved
    assert isinstance(current["created"], str)
    context = _context(promoted_created=current["created"])
    assert compare_contracts(approved, current, context) == ()


def test_outcome_is_permitted_only_as_the_driver_wrote_it():
    outcome = {"status": "completed", "summary": "Done."}
    add = _set("outcome", value=copy.deepcopy(outcome))
    edited = _set("outcome", value={**outcome, "summary": "Done, trust me."})

    assert _summary(_compare(add, driver_outcome=outcome)) == [("outcome", True)]
    assert _summary(_compare(edited, driver_outcome=outcome)) == [("outcome", False)]
    assert _compare(lambda contract: None, driver_outcome=outcome) == ()


def test_missing_or_unreadable_contract_is_never_approved(tmp_path):
    from maid_runner.orchestration.contract_comparison import (
        ContractError,
        compare_contracts,
        read_contract,
        unapproved_test_edits,
    )

    with pytest.raises(ContractError, match="no approved copy"):
        compare_contracts(None, _contract(), _context())
    with pytest.raises(ContractError, match="no approved copy"):
        unapproved_test_edits(None, [], _context())
    looped = _contract()
    looped["files"]["loop"] = looped
    for broken in ([], None, {1: "a"}, {"a": {True: 1}}, {"a": {1, 2}}, looped):
        with pytest.raises(ContractError):
            compare_contracts(_contract(), broken, _context())
    with pytest.raises(ContractError, match="missing.yaml"):
        read_contract(tmp_path / "missing.yaml")
    for suffix, text in (
        ("yaml", "a: ["),
        ("yaml", "- a"),
        ("yaml", "a: 1\na: 2\n"),
        ("yaml", "a: .nan\n"),
        ("json", "{not json"),
        ("json", "[" * 100_000),
    ):
        path = tmp_path / f"broken.{suffix}"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ContractError):
            read_contract(path)


def test_read_contract_gives_values_that_json_keeps(tmp_path):
    import json

    from maid_runner.orchestration.contract_comparison import read_contract

    path = tmp_path / "a.manifest.yaml"
    path.write_text(
        "goal: A\ncreated: 2026-01-02T03:04:05Z\nday: 2026-01-02\n", encoding="utf-8"
    )
    contract = read_contract(path)

    assert contract == {
        "goal": "A",
        "created": "2026-01-02T03:04:05+00:00",
        "day": "2026-01-02",
    }
    assert json.loads(json.dumps(contract)) == contract


def _unapproved(*paths, approved=None, **context):
    from maid_runner.orchestration.contract_comparison import unapproved_test_edits

    return unapproved_test_edits(
        approved or _contract(), list(paths), _context(**context)
    )


def test_declared_own_new_and_unrelated_files_may_change():
    assert (
        _unapproved(
            "tests/test_api.py",  # files.edit
            "tests/test_pinned.py",  # replaces_test_pins
            NEW_TEST,
            "src/limit.py",
            "src/api.py",
            "README.md",
        )
        == ()
    )


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_existing.py",
        "tests/test_second_child.py",
        "tests/helpers.py",
        "tests/conftest.py",
        "src/limits/test_runner.py",
        "pyproject.toml",
        "tests/unit/conftest.py",
        "tests/new_helpers.py",
        "tests/data/limit.json",
        "conftest.py",
        "pytest.ini",
        "web/vitest.config.ts",
        "jest.setup.js",
        "web/package.json",
        ".pytest.ini",
        "tox.ini",
        "setup.cfg",
        ".coveragerc",
        "noxfile.py",
        ".mocharc.json",
        "deno.json",
        "deno.jsonc",
        "bunfig.toml",
        "foundry.toml",
        "Cargo.toml",
        "vite.config.js",
        "vitest.workspace.ts",
        "playwright.config.ts",
        "cypress.config.ts",
        "babel.config.js",
        "test/support.py",
        "web/spec/support.js",
        "web/specs/support.js",
        "e2e/support.ts",
        "tests/README.md",
        '"tests/test_\\303\\251.py"',
        "Tests/test_existing.py",
        "tests/test_api_v2.py",
        "Tests/support.py",
        "web/__tests__/setup.ts",
        ".venv/test_limit.py",
    ],
)
def test_undeclared_test_helper_or_runner_file_needs_approval(path):
    assert _unapproved(NEW_TEST, path, "src/limit.py") == (path,)


def test_existing_test_declared_only_as_new_or_scope_needs_approval():
    approved = _contract()
    for path in ("tests/test_existing.py", "tests/test_second_child.py"):
        approved["files"]["create"].append({"path": path, "artifacts": [TEST]})
    approved["files"]["scope"].append({"path": "tests/helpers.py", "reason": "x"})
    approved["files"]["read"].append("tests/conftest.py")

    paths = (
        "tests/conftest.py",
        "tests/helpers.py",
        "tests/test_existing.py",
        "tests/test_second_child.py",
    )
    assert _unapproved(*reversed(paths), approved=approved) == paths


def test_approved_edit_is_not_asked_about_again():
    from maid_runner.orchestration.contract_comparison import compare_contracts

    entry = {"path": "tests/conftest.py", "artifacts": [{"kind": "x", "name": "y"}]}
    current = _contract()
    current["files"]["edit"].append(entry)
    current["files"]["create"].append({**entry, "path": "tests/new_helpers.py"})
    current["files"]["scope"].append({"path": "pyproject.toml", "reason": "x"})
    paths = ("pyproject.toml", "tests/conftest.py", "tests/new_helpers.py")

    assert not any(
        change.permitted
        for change in compare_contracts(_contract(), current, _context())
    )
    assert _unapproved(*paths) == paths
    # The person approves once, and the approved copy is replaced.
    assert compare_contracts(current, current, _context()) == ()
    assert _unapproved(*paths, approved=current) == ()


def test_existing_data_file_can_be_approved_through_scope():
    approved = _contract()
    paths = ("tests/data/limit.json", "tests/helpers.mts", "tests/helpers.py")
    approved["files"]["scope"] += [{"path": path, "reason": "x"} for path in paths]
    base = _context().base_paths | {"tests/data/limit.json", "tests/helpers.mts"}

    assert _unapproved(*paths, base_paths=base) == paths
    # A helper has artifacts to declare in files.edit; a data file has none.
    assert _unapproved(*paths, approved=approved, base_paths=base) == (
        "tests/helpers.mts",
        "tests/helpers.py",
    )


def test_existing_data_file_declared_as_new_needs_approval():
    approved = _contract()
    path = "tests/data/limit.json"
    approved["files"]["create"].append({"path": path, "artifacts": []})
    base = _context().base_paths | {path}

    assert _unapproved(path, approved=approved, base_paths=base) == (path,)


def test_approved_deletion_of_a_test_is_permitted():
    approved = _contract()
    approved["files"]["delete"].append({"path": "tests/test_existing.py"})

    assert _unapproved("tests/test_existing.py", approved=approved) == ()
