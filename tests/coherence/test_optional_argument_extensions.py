"""Coherence for successive declarations in active manifest order."""

from dataclasses import replace

import pytest

from maid_runner.coherence.checks.duplicate import DuplicateCheck
from maid_runner.coherence.checks.signature import SignatureCheck
from maid_runner.coherence.result import IssueType
from maid_runner.core.types import (
    ArgSpec,
    ArtifactKind,
    ArtifactSpec,
    FileMode,
    FileSpec,
    Manifest,
)
from maid_runner.graph.builder import GraphBuilder

KEY = ArgSpec("key", "str")
LIMIT = ArgSpec("limit", "int", "10")
OFFSET = ArgSpec("offset", "int", "0")
LOOKUP = ArtifactSpec(ArtifactKind.FUNCTION, "lookup", args=(KEY,), returns="str")
EXTENDED = replace(LOOKUP, args=(KEY, LIMIT))


def _issues(*artifacts, same_manifest=False):
    groups = [artifacts] if same_manifest else [(art,) for art in artifacts]
    manifests = [
        Manifest(
            slug=f"v{i}",
            source_path=f"manifests/v{i}.manifest.yaml",
            goal="Provide lookup",
            validate_commands=(("pytest", "test_sample.py"),),
            files_edit=(FileSpec("sample.py", group, mode=FileMode.EDIT),),
        )
        for i, group in enumerate(groups)
    ]
    graph = GraphBuilder().build_from_manifests(manifests)
    return DuplicateCheck().run(graph, manifests) + SignatureCheck().run(
        graph, manifests
    )


def test_defaulted_limit_preserves_original_lookup():
    assert _issues(LOOKUP, EXTENDED) == []


def test_method_accepts_successive_defaulted_extensions():
    method = replace(LOOKUP, kind=ArtifactKind.METHOD, of="Index")
    assert (
        _issues(
            method,
            replace(method, args=(KEY, LIMIT)),
            replace(method, args=(KEY, LIMIT, OFFSET)),
        )
        == []
    )


@pytest.mark.parametrize(
    ("original", "later"),
    [
        (LOOKUP, replace(LOOKUP, args=(KEY, ArgSpec("limit", "int")))),
        (LOOKUP, replace(LOOKUP, args=(KEY, ArgSpec("count"), OFFSET))),
        (LOOKUP, replace(LOOKUP, args=(ArgSpec("key", "bytes"), LIMIT))),
        (LOOKUP, replace(LOOKUP, args=(LIMIT, KEY))),
        (LOOKUP, replace(EXTENDED, returns="bytes")),
        (LOOKUP, replace(EXTENDED, is_async=True)),
        (LOOKUP, replace(EXTENDED, signature="other")),
        (EXTENDED, LOOKUP),
        (EXTENDED, replace(EXTENDED, args=(KEY, replace(LIMIT, default="5"), OFFSET))),
    ],
)
def test_breaking_changes_still_warn(original, later):
    issues = _issues(original, later)
    assert [issue.issue_type for issue in issues] == [
        IssueType.DUPLICATE,
        IssueType.SIGNATURE_CONFLICT,
    ]
    assert all(issue.artifact == "lookup" for issue in issues)


def test_two_incompatible_extensions_of_one_prefix_still_warn():
    issues = _issues(LOOKUP, EXTENDED, replace(LOOKUP, args=(KEY, OFFSET)))
    assert [(issue.issue_type, issue.manifests) for issue in issues] == [
        (IssueType.DUPLICATE, ("v0", "v1", "v2")),
        (IssueType.SIGNATURE_CONFLICT, ("v1", "v2")),
    ]


def test_unrelated_class_duplicate_still_warns():
    original = ArtifactSpec(ArtifactKind.CLASS, "Index", bases=("Base",))
    issues = _issues(original, replace(original, bases=("Other",)))
    assert [issue.issue_type for issue in issues] == [IssueType.DUPLICATE]


def test_same_manifest_redeclaration_is_not_chain_evolution():
    issues = _issues(LOOKUP, EXTENDED, same_manifest=True)
    assert [issue.issue_type for issue in issues] == [
        IssueType.DUPLICATE,
        IssueType.SIGNATURE_CONFLICT,
    ]
