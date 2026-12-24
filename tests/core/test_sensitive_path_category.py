"""Behavioral contract for the public sensitive-path check of ``maid assess``.

The canonical paths and their categories were recorded from the check before it
became public, so they also protect ``maid assess`` from drifting.
"""

from __future__ import annotations

import os
import subprocess

import pytest

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing name a test failure instead of a collection error.
try:
    from maid_runner.core.change_assessment import SensitivePathCategory
except ImportError:
    pass

HUMAN_GATE = [
    "src/auth/session.py",
    "src/OAuthClient.py",
    "src/userPermissions.ts",
    "tests/test_auth_limit.py",
    "src/security/headers.py",
    "db/migrations/0001_init.sql",
    "maid_runner/schemas/manifest.v2.schema.json",
    "manifests/add-limit.manifest.yaml",
    "manifests/drafts/136-00-x.epic.yaml",
    "manifests/drafts/add-limit.manifest.yaml",
    "contracts/add-limit.manifest.yml",
    ".maid/plan-locks/add-limit.lock.json",
    # Every word that marks a path, one path per word.
    "src/auth/x.py",
    "src/authz/x.py",
    "src/authentication/x.py",
    "src/authorization/x.py",
    "src/acl/x.py",
    "src/oauth/x.py",
    "src/oidc/x.py",
    "src/rbac/x.py",
    "src/saml/x.py",
    "src/security/x.py",
    "src/permission/x.py",
    "src/permissions/x.py",
    "src/schema/x.py",
    "src/schemas/x.py",
    "src/migration/x.py",
    "src/migrations/x.py",
    "src/manifest/x.py",
    "src/manifests/x.py",
    "src/auth2.py",
]
BUILD = [
    ".github/workflows/test.yml",
    ".github/workflows/README.md",
    ".circleci/config.yml",
    "ci/run.sh",
    "pyproject.toml",
    "web/package.json",
    "Dockerfile",
    "Makefile",
    "build/auth.py",
    "CMakeLists.txt",
    # Every other build file name.
    ".travis.yml",
    ".gitlab-ci.yml",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
    "build.bash",
    "build.gradle",
    "build.gradle.kts",
    "build.ps1",
    "build.py",
    "build.sh",
    "Cargo.toml",
    "ci.yaml",
    "ci.yml",
    "go.mod",
    "Jenkinsfile",
    "pom.xml",
    "tox.ini",
]
ORDINARY = [
    "src/author.py",
    "src/authority.py",
    "src/widget.py",
    "docs/security.md",
    "docs/auth/guide.mdx",
    "manifests/README.md",
    "src/schematic.py",
    ".maid/plan-locks/notes.txt",
    ".github/CODEOWNERS",
    "uv.lock",
    "src/rebuild.py",
    "src/circuit.py",
    "docs/auth.rst",
    "docs/auth.txt",
    "src/.circleci/x.py",
    "src/.github/workflows/run.py",
    "src/workflows/run.py",
    ".maid/plan-locks/x.json",
]
# Legal names that not every file system can hold, so no test creates them.
UNUSUAL = {
    "src/auth..py": "human-gate",
    "src/a..b/widget.py": None,
    "src/.../widget.py": None,
    "src/x:auth.py": "human-gate",
    "src/x:widget.py": None,
    "SRC/AUTH/X.PY": "human-gate",
    "MAKEFILE": "build",
    ".MAID/plan-locks/x.lock.json": None,
}


def _expected():
    return {
        **dict.fromkeys(HUMAN_GATE, "human-gate"),
        **dict.fromkeys(BUILD, "build"),
        **dict.fromkeys(ORDINARY, None),
    }


def _category(path):
    from maid_runner.core.change_assessment import sensitive_path_category

    category = sensitive_path_category(path)
    return None if category is None else category.value


def test_categories_are_named_and_complete():
    from maid_runner.core.change_assessment import sensitive_path_category

    assert SensitivePathCategory.HUMAN_GATE.value == "human-gate"
    assert SensitivePathCategory.BUILD.value == "build"
    assert len(SensitivePathCategory) == 2
    assert (
        sensitive_path_category("src/auth/session.py")
        is SensitivePathCategory.HUMAN_GATE
    )
    assert sensitive_path_category("Makefile") is SensitivePathCategory.BUILD


def test_every_recorded_path_keeps_its_category():
    assert {path: _category(path) for path in _expected()} == _expected()


def test_unusual_but_legal_names_are_classified_not_refused():
    assert {path: _category(path) for path in UNUSUAL} == UNUSUAL


@pytest.mark.parametrize(
    "spelling",
    [
        lambda path: "./" + path,
        lambda path: "././" + path,
        lambda path: path.replace("/", "\\"),
        lambda path: ".\\" + path.replace("/", "\\"),
        lambda path: path + "/",
        lambda path: path.replace("/", "//"),
        lambda path: path.replace("/", "/./"),
    ],
)
def test_other_spellings_of_a_path_keep_its_category(spelling):
    expected = _expected()
    assert {path: _category(spelling(path)) for path in expected} == expected


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "./",
        "..",
        "../auth.py",
        "src/../.github/workflows/test.yml",
        "src\\..\\Makefile",
        "/etc/auth.conf",
        "\\\\server\\auth.py",
        "C:\\repo\\auth.py",
        "c:/repo/src/widget.py",
        "C:auth.py",
    ],
)
def test_path_that_does_not_name_a_repository_file_is_refused(path):
    from maid_runner.core.change_assessment import sensitive_path_category

    assert sensitive_path_category("src/widget.py") is None
    with pytest.raises(ValueError, match="repository-relative"):
        sensitive_path_category(path)


def _assess_new_files(tmp_path, paths):
    from maid_runner.core.change_assessment import assess_change_signals
    from maid_runner.core.diff_scope import DiffScopeBaseline

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(
            ["git", *identity, *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    baseline = git("rev-parse", "HEAD")
    for path in paths:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    return assess_change_signals(
        tmp_path, DiffScopeBaseline(source="since", commitish=baseline)
    )


def test_assessment_reports_exactly_the_paths_with_a_category(tmp_path):
    signals = _assess_new_files(tmp_path, _expected())

    assert set(signals.changed_paths) == set(_expected())
    assert set(signals.sensitive_paths) == {
        path for path in signals.changed_paths if _category(path) is not None
    }


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot hold this file name")
def test_assessment_still_accepts_a_changed_file_the_public_check_refuses(tmp_path):
    from maid_runner.core.change_assessment import (
        recommend_verify_profile,
        sensitive_path_category,
    )

    ordinary = [f"src/module_{index}.py" for index in range(7)]
    signals = _assess_new_files(tmp_path, [*ordinary, "C:auth.py"])

    assert signals.sensitive_paths == ("C:auth.py",)
    assert recommend_verify_profile(signals).human_gate_expected is True
    with pytest.raises(ValueError, match="repository-relative"):
        sensitive_path_category("C:auth.py")


def test_only_the_human_gate_category_can_expect_a_person():
    from maid_runner.core.change_assessment import (
        ChangeSignalSummary,
        recommend_verify_profile,
    )

    ordinary = tuple(f"src/module_{index}.py" for index in range(7))
    for path, category in _expected().items():
        recommendation = recommend_verify_profile(
            ChangeSignalSummary(
                changed_paths=(*ordinary, path),
                sensitive_paths=(path,) if category else (),
                public_artifact_changes=0,
                risk_priorities=(),
            )
        )
        expects_person = _category(path) == "human-gate"
        assert recommendation.human_gate_expected is expects_person, path
