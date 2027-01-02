from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import pytest


def _row():
    from maid_runner.core.verification_obligation import VerificationObligation

    return VerificationObligation(
        manifest_path="./m.yaml",
        scope="artifact",
        rule="coverage",
        file_path="x.py",
        artifact_kind="method",
        qualified_name="A.f",
        signature="(int)",
        command=None,
        property_id=None,
        requirement="Executed",
        required=False,
        evidence_kind="runtime",
        source=None,
        status="pending",
        diagnostic=None,
    )


def test_obligation_identity_survives_relocation_reordering_and_new_evidence():
    row = _row()
    assert (
        row.obligation_id
        == "v1:92580652b018eb505c6aa209f67d68967a60132e865afc7d306544f8415a7c34"
    )
    assert (
        row.manifest_path,
        row.scope,
        row.rule,
        row.file_path,
        row.artifact_kind,
        row.qualified_name,
        row.signature,
        row.command,
        row.property_id,
    ) == (
        "m.yaml",
        "artifact",
        "coverage",
        "x.py",
        "method",
        "A.f",
        "(int)",
        None,
        None,
    )
    for root in (Path("/tmp/a"), Path("/tmp/b")):
        observed = replace(
            row,
            manifest_path=str((root / "m.yaml").relative_to(root)),
            file_path="./x.py",
            requirement="Hit",
            required=True,
            source="runner",
            status="failed",
            diagnostic="miss",
        )
        assert (
            observed.requirement,
            observed.required,
            observed.evidence_kind,
            observed.source,
            observed.status,
            observed.diagnostic,
        ) == ("Hit", True, "runtime", "runner", "failed", "miss")
        assert observed.obligation_id == row.obligation_id
    assert replace(row, file_path="src//a.py").file_path == "src/a.py"
    with pytest.raises(FrozenInstanceError):
        row.status = "failed"


def test_obligation_keys_distinguish_owners_overloads_commands_and_properties():
    from maid_runner.core.verification_obligation import order_obligations

    row = _row()
    cmd = replace(
        row,
        scope="command",
        rule="implementation",
        evidence_kind="command",
        command=("a", "b c"),
        file_path=None,
        artifact_kind=None,
        qualified_name=None,
        signature=None,
    )
    rows = (
        row,
        replace(row, qualified_name="B.f"),
        replace(row, signature="(str)"),
        replace(row, property_id="p"),
        cmd,
        replace(cmd, command=("a b", "c")),
        replace(cmd, rule="acceptance"),
        replace(row, file_path="X.py"),
        replace(row, manifest_path="other.yaml"),
    )
    assert len({r.obligation_id for r in rows}) == len(rows)
    assert order_obligations(rows) == order_obligations(rows[::-1])


def test_obligation_records_reject_invalid_scope_paths_and_states():
    for changes in [
        dict(scope="x"),
        dict(scope="stage"),
        dict(command=("x",)),
        dict(evidence_kind="stage"),
        dict(rule=" "),
        dict(requirement=""),
        dict(qualified_name=""),
        dict(file_path=None),
        dict(manifest_path="/m"),
        dict(file_path="a/../b"),
        dict(file_path="."),
        dict(status="ok"),
        dict(status="satisfied"),
        dict(status="skipped", source="runner"),
    ]:
        with pytest.raises(ValueError):
            replace(_row(), **changes)


def test_obligation_order_is_stable_and_rejects_duplicate_ids():
    from maid_runner.core.verification_obligation import order_obligations

    row = _row()
    other = replace(row, property_id="second")
    assert order_obligations((row, other)) == tuple(
        sorted((row, other), key=lambda r: r.obligation_id)
    )
    for dup in (row, replace(row, required=True)):
        with pytest.raises(ValueError):
            order_obligations((row, dup))
