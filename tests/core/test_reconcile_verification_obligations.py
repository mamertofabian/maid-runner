from dataclasses import replace
import pytest
from maid_runner.core.types import (
    Manifest,
    FileSpec,
    ArtifactSpec,
    ArtifactKind,
    AcceptanceConfig,
)
from maid_runner.core.result import (
    VerificationResult,
    VerificationStageResult as Stage,
    TestRunResult as Run,
    BatchTestResult,
    ValidationError,
    Location,
    ErrorCode,
)
from maid_runner.core.artifact_coverage import (
    ArtifactCoverageFinding,
    ArtifactCoverageReport,
)
from maid_runner.core.knockout import (
    KnockoutArtifactIdentity,
    KnockoutReport,
    KnockoutResult,
    KnockoutDifferentialProof,
)

CMD = ("python", "test.py")
M = Manifest(
    "m",
    "manifests/m.manifest.yaml",
    "demo",
    (CMD,),
    files_create=(FileSpec("x.py", (ArtifactSpec(ArtifactKind.FUNCTION, "f"),)),),
    acceptance=AcceptanceConfig((("accept",),)),
)
STAGES = ("schema", "artifact_coverage", "knockout", "tests")
COV = ArtifactCoverageReport(
    (ArtifactCoverageFinding("f", "function", None, "x.py", True),), ()
)
PROOF = KnockoutDifferentialProof(
    KnockoutArtifactIdentity("x.py", "f", "function", None), CMD, 0, 1, 0, (), True, ()
)
KO = KnockoutReport(
    (KnockoutResult("f", "function", None, "x.py", True, 1, proof=PROOF),), ()
)


def _observe(
    stages,
    coverage=None,
    knockout=None,
    current=True,
    origins=(),
    manifest=M,
    selected=True,
):
    from maid_runner.core.obligation_evidence import (
        expected_obligations,
        reconcile_obligations,
    )

    planned = expected_obligations(manifest, STAGES, selected)
    rows = reconcile_obligations(
        planned,
        manifest,
        VerificationResult(stages),
        coverage,
        knockout,
        current,
        current,
        origins,
    )
    assert [r.obligation_id for r in rows] == [r.obligation_id for r in planned]
    return {(r.scope, r.rule): r.status for r in rows}


def _tests(slug):
    run = Run(slug, ("/bin/python", "test.py"), 0, "", "", 1)
    return Stage("tests", True, _tests=BatchTestResult([run], 1, 1, 0))


def test_partial_verification_preserves_all_six_states_and_ids():
    err = ValidationError(ErrorCode.VALIDATOR_NOT_AVAILABLE, "missing")
    states = _observe(
        (
            Stage("schema", True),
            Stage("artifact_coverage", False, _errors=(err,)),
            Stage("knockout", True),
        )
    )
    assert set(states.values()) == {
        "satisfied",
        "failed",
        "skipped",
        "pending",
        "unsupported",
        "inconclusive",
    }
    assert states["stage", "artifact_coverage"] == "failed"
    assert states["artifact", "coverage"] == "unsupported"


def test_command_success_never_satisfies_artifact_checks():
    states = _observe((_tests("m"),), origins=((CMD,),))
    assert states["command", "implementation"] == "satisfied"
    assert states["artifact", "coverage"] == states["artifact", "knockout"] == "pending"


def test_stale_ambiguous_and_limited_evidence_remains_inconclusive():
    stages = (Stage("artifact_coverage", True), Stage("knockout", True))
    assert (
        _observe(stages, replace(COV, provenance="partial"), KO)["artifact", "coverage"]
        == "inconclusive"
    )
    unsupported = replace(
        COV, errors=(ValidationError(ErrorCode.VALIDATOR_NOT_AVAILABLE, "missing"),)
    )
    assert _observe(stages, unsupported, KO)["artifact", "coverage"] == "unsupported"
    for code in (ErrorCode.VALIDATOR_NOT_AVAILABLE, ErrorCode.KNOCKOUT_HARNESS_FAILURE):
        proof = replace(PROOF, diagnostics=(ValidationError(code, "invalid proof"),))
        incomplete = replace(KO, results=(replace(KO.results[0], proof=proof),))
        assert (
            _observe(stages, COV, incomplete)["artifact", "knockout"] == "inconclusive"
        )
    for name, expected in (("f", "inconclusive"), ("g", "satisfied")):
        cov_error = ValidationError(
            ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS,
            f"No body line of declared artifact '{name}' was executed by tests",
            location=Location(file="x.py"),
        )
        ko_error = ValidationError(
            ErrorCode.ARTIFACT_KNOCKOUT_NOT_DETECTED,
            f"Validate commands did not provide mutation-caused differential detection for {name} in x.py.",
            location=Location(file="x.py"),
        )
        cov = replace(
            COV,
            errors=(cov_error,),
            findings=(
                *COV.findings,
                replace(COV.findings[0], artifact_name="g", executed=False),
            ),
        )
        ko = replace(
            KO,
            errors=(ko_error,),
            results=(
                *KO.results,
                replace(KO.results[0], artifact_name="g", detected=False, proof=None),
            ),
        )
        statuses = _observe(stages, cov, ko)
        assert (
            statuses["artifact", "coverage"]
            == statuses["artifact", "knockout"]
            == expected
        )
    states = _observe(stages, COV, KO, False)
    assert (
        states["artifact", "coverage"]
        == states["artifact", "knockout"]
        == "inconclusive"
    )
    states = _observe(
        stages, replace(COV, findings=COV.findings * 2), KnockoutReport((), ())
    )
    assert (
        states["artifact", "coverage"]
        == states["artifact", "knockout"]
        == "inconclusive"
    )


def test_fresh_coverage_and_knockout_distinguish_hits_from_violations():
    stages = (Stage("artifact_coverage", True), Stage("knockout", True))
    states = _observe(stages, COV, KO)
    assert (
        states["artifact", "coverage"] == states["artifact", "knockout"] == "satisfied"
    )
    states = _observe(
        tuple(replace(s, success=False) for s in stages),
        replace(COV, findings=(replace(COV.findings[0], executed=False),)),
        replace(
            KO,
            results=(
                replace(
                    KO.results[0],
                    detected=False,
                    proof=replace(PROOF, mutant_exit_code=0),
                ),
            ),
        ),
    )
    assert states["artifact", "coverage"] == states["artifact", "knockout"] == "failed"


def test_fail_fast_retains_unrun_stages_and_stream_specific_commands():
    states = _observe((Stage("schema", False),))
    assert states["stage", "tests"] == states["command", "implementation"] == "pending"
    assert states["command", "acceptance"] == "skipped"
    assert (
        _observe((Stage("schema", True, skip_reason="omitted"),))["stage", "schema"]
        == "skipped"
    )


def test_command_selection_handles_batch_rewrites_acceptance_and_task_exclusions():
    assert (
        _observe((_tests("batch"),), origins=((CMD,),))["command", "implementation"]
        == "inconclusive"
    )
    assert _observe((), selected=False)["command", "implementation"] == "skipped"
    with pytest.raises(ValueError):
        _observe((_tests("m"),), origins=((("wrong",),),))


def test_negative_findings_with_harness_or_execution_errors_are_inconclusive():
    errors = (ValidationError(ErrorCode.KNOCKOUT_HARNESS_FAILURE, "invalid"),)
    states = _observe(
        (Stage("artifact_coverage", False), Stage("knockout", False)),
        replace(
            COV, findings=(replace(COV.findings[0], executed=False),), errors=errors
        ),
        replace(
            KO,
            results=(replace(KO.results[0], detected=False, proof=None),),
            errors=errors,
        ),
    )
    assert (
        states["artifact", "coverage"]
        == states["artifact", "knockout"]
        == "inconclusive"
    )


def test_attribution_preserves_overloads_and_fail_fast_command_identity():
    from maid_runner.core.obligation_evidence import (
        expected_obligations,
        reconcile_obligations,
    )

    second = ("python", "later.py")
    artifacts = tuple(
        ArtifactSpec(ArtifactKind.FUNCTION, "f", signature=s)
        for s in ("(int)", "(str)")
    )
    manifest = replace(
        M, files_create=(FileSpec("x.py", artifacts),), validate_commands=(CMD, second)
    )
    plan = expected_obligations(manifest, STAGES, True)
    assert all(r.required == (r.scope == "stage") for r in plan)
    failure = Run("m", CMD, 1, "", "", 1)
    result = VerificationResult(
        (
            Stage("artifact_coverage", True),
            Stage("tests", False, _tests=BatchTestResult([failure], 1, 0, 1)),
        )
    )
    rows = reconcile_obligations(
        plan, manifest, result, COV, None, True, False, ((CMD,),)
    )
    assert {r.command: r.status for r in rows if r.scope == "command"} == {
        CMD: "failed",
        second: "pending",
        ("accept",): "skipped",
    }
    assert {r.signature: r.status for r in rows if r.rule == "coverage"} == {
        "(int)": "inconclusive",
        "(str)": "inconclusive",
    }
    completed = reconcile_obligations(
        plan, manifest, result, COV, None, True, False, ((CMD,),), tests_completed=True
    )
    assert {r.command: r.status for r in completed if r.scope == "command"} == {
        CMD: "failed",
        second: "inconclusive",
        ("accept",): "skipped",
    }
    assert all(
        r.status == "skipped"
        for r in expected_obligations(manifest, STAGES, False)
        if r.scope == "command"
    )
