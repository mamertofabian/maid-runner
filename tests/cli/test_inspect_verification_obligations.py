import argparse
import json
import os
import sys
import subprocess
from pathlib import Path
import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.core.verify_summary import VerifySummary

M = "manifests/gate.manifest.yaml"
VERIFY = ["verify", "--summary", "--no-changed-scope"]
VIEW = ["--obligations", M]
READ = ["obligations", M]
SECRET = "secret122CANARY"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    Path("src").mkdir()
    Path("tests").mkdir()
    Path("src/gate.py").write_text(
        "def gate() -> str:\n    value = 'ok'\n    return value\n"
    )
    Path("tests/test_gate.py").write_text(
        "from src.gate import gate\n\ndef test_gate():\n    assert gate() == 'ok'\n"
    )
    data = dict(
        schema="2",
        goal="Check gate",
        type="feature",
        files=dict(
            create=[
                dict(
                    path="src/gate.py",
                    artifacts=[
                        dict(kind="function", name="gate", args=[], returns="str")
                    ],
                )
            ],
            read=["tests/test_gate.py"],
        ),
        validate=["python -m pytest tests/test_gate.py -q"],
    )
    Path(M).write_text(yaml.safe_dump(data))
    return tmp_path / "report.json"


def _run(cap, args, code):
    result = main(args)
    out, err = cap.readouterr()
    assert SECRET not in out + err and "OUTPUT_CANARY" not in out + err
    assert result == code, (out, err)
    return out


def _save(project, cap):
    output = _run(cap, VERIFY + VIEW + ["--json"], 0)
    project.write_text(output)
    return json.loads(output)["obligations"]


def test_inspection_without_report_is_read_only_and_pending(project, capsys):
    from maid_runner.cli.commands.obligations import cmd_obligations

    before = {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}
    assert (
        cmd_obligations(
            argparse.Namespace(
                manifest=M, report=None, json=True, manifest_dir="manifests"
            )
        )
        == 1
    )
    report = json.loads(capsys.readouterr().out)["obligations"]
    assert report["counts"]["pending"] > 0
    assert before == {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}


def test_verify_summary_round_trips_ordered_obligations_and_counts(project, capsys):
    assert VerifySummary(True, (), (), (), (), (), (), 0, 0).obligations == ()
    report = _save(project, capsys)
    args = READ + ["--report", str(project)]
    assert json.loads(_run(capsys, args + ["--json"], 0))["obligations"] == report
    text = _run(capsys, args, 0)
    ids = [row["obligation_id"] for row in report["records"]]
    assert ids == sorted(set(ids)) and all(i in text for i in ids)
    assert report["version"] == 1 and len(report["counts"]) == 6
    for state, count in report["counts"].items():
        assert f"{state}={count}" in text
        assert count == sum(r["status"] == state for r in report["records"])


def test_inspection_rejects_malformed_wrong_scope_and_stale_reports(project, capsys):
    report = _save(project, capsys)
    args = READ + ["--report", str(project)]
    envelope = json.loads(project.read_text())
    for invalid in ({"obligations": report}, dict(envelope, success=False)):
        project.write_text(json.dumps(invalid))
        assert "Invalid" in _run(capsys, args, 2)
    first, *rest = report["records"]
    for change in [
        dict(records=[dict(first, status="unknown"), *rest]),
        dict(records=[first, first, *rest]),
        dict(records=[dict(first, required=not first["required"]), *rest]),
        dict(counts=dict(report["counts"], failed=999)),
        dict(version=9),
        dict(records=[]),
        dict(manifest="other"),
        dict(counts={}),
        dict(provenance=None),
    ]:
        project.write_text(
            json.dumps(dict(envelope, obligations=dict(report, **change)))
        )
        assert "Invalid" in _run(capsys, args, 2)
    project.write_text('{"obligations":{}, "obligations":' + json.dumps(report) + "}")
    _run(capsys, args, 2)
    project.write_text(json.dumps(envelope))
    Path("src/gate.py").write_text("changed")
    _run(capsys, args, 2)


def test_obligation_view_preserves_verify_exits_and_default_output(project, capsys):
    for code in [0, 1]:
        if code:
            Path("src/gate.py").write_text(
                "def gate() -> str:\n    value = 'bad'\n    return value\n"
            )
        assert "obligations" not in json.loads(_run(capsys, VERIFY + ["--json"], code))
        assert "obligations" in json.loads(
            _run(capsys, VERIFY + VIEW + ["--json"], code)
        )
    _run(capsys, ["verify"] + VIEW, 2)
    Path(".maidrc.yaml").write_text(
        "test_execution:\n  pytest_workers: 2\n  accepted_pytest_worker_counts: [2]\n  parallel_without_history: true\n  max_processes: 4\n"
    )
    for code, status in ((1, "failed"), (0, "satisfied")):
        if code == 0:
            Path("src/gate.py").write_text(
                "def gate() -> str:\n    value = 'ok'\n    return value\n"
            )
        output = _run(capsys, VERIFY + VIEW + ["--json", "--pytest-workers", "2"], code)
        rows = json.loads(output)["obligations"]["records"]
        assert [r["status"] for r in rows if r["scope"] == "command"] == [status]


def test_inspection_distinguishes_required_and_advisory_rows(project, capsys):
    report = _save(project, capsys)
    assert any(
        not r["required"] and r["status"] != "satisfied" for r in report["records"]
    )
    assert all(r["status"] == "satisfied" for r in report["records"] if r["required"])
    _run(capsys, READ + ["--report", str(project)], 0)
    for flag in ("--attestation=", "--delivered="):
        output = _run(capsys, VERIFY + VIEW + [flag, "--json"], 1)
        project.write_text(output)
        checked = json.loads(
            _run(capsys, READ + ["--report", str(project), "--json"], 1)
        )
        assert any(
            row["rule"] == "delivery_attestation"
            and row["required"]
            and row["status"] == "failed"
            for row in checked["obligations"]["records"]
        )


def test_inspection_redacts_secrets_and_rejects_untrusted_paths(project, capsys):
    for args in [READ, VERIFY + VIEW]:
        assert "Invalid" in _run(capsys, args + ["--" + SECRET], 2)
    assert "Invalid" in _run(
        capsys, VERIFY + VIEW + ["--sarif", SECRET + "/missing/result.sarif"], 2
    )
    assert "Invalid" in _run(capsys, READ + ["--report="], 2)
    project.write_text(SECRET)
    assert "Invalid" in _run(capsys, READ + ["--report", str(project)], 2)
    _run(capsys, ["obligations", "../" + project.name], 2)
    _run(capsys, ["obligations", "manifests/missing.yaml"], 2)


def test_live_batch_and_excluded_commands_preserve_attribution(project, capsys):
    data = yaml.safe_load(Path(M).read_text())
    Path("tests/test_two.py").write_text(Path("tests/test_gate.py").read_text())
    data["files"]["read"].append("tests/test_two.py")
    data["validate"].append("python -m pytest tests/test_two.py -q")
    Path(M).write_text(yaml.safe_dump(data))
    rows = _save(project, capsys)["records"]
    assert [r["status"] for r in rows if r["scope"] == "command"] == [
        "inconclusive"
    ] * 2
    data["validate"].append("python -m pytest tests/test_gate.py -x")
    Path(M).write_text(yaml.safe_dump(data))
    Path("tests/test_two.py").write_text(
        Path("tests/test_gate.py").read_text().replace("'ok'", "'wrong'")
    )
    output = _run(capsys, VERIFY + VIEW + ["--json", "--fail-fast"], 1)
    records = json.loads(output)["obligations"]["records"]
    assert sorted(r["status"] for r in records if r["scope"] == "command") == [
        "inconclusive",
        "inconclusive",
        "pending",
    ]
    Path("tests/test_gate.py").unlink()
    data["files"]["read"] = ["tests/test_two.py"]
    data["validate"] = [
        "python -m pytest tests/test_two.py -q",
        "python -m pytest tests/test_two.py::test_gate -q",
    ]
    Path(M).write_text(yaml.safe_dump(data))
    output = _run(capsys, VERIFY + VIEW + ["--json", "--keep-going"], 1)
    rows = json.loads(output)["obligations"]["records"]
    assert sorted(r["status"] for r in rows if r["scope"] == "command") == [
        "failed",
        "inconclusive",
    ]
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "user.name=fixture",
            "commit",
            "-qm",
            "fixture",
        ],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    Path("src/gate.py").write_text("def other(): return 1\n")
    output = _run(
        capsys,
        VERIFY
        + VIEW
        + ["--json", "--fail-fast", "--test-scope", "task", "--since", "HEAD"],
        1,
    )
    records = json.loads(output)["obligations"]["records"]
    assert {r["status"] for r in records if r["scope"] == "command"} == {"skipped"}


def test_failing_opt_in_output_redacts_argv_and_captured_output(project, capsys):
    Path(M).write_text(
        Path(M).read_text().replace("test_gate.py -q", "test_gate.py -q -k " + SECRET)
    )
    test = Path("tests/test_gate.py")
    test.write_text(
        test.read_text()
        .replace("test_gate()", "test_" + SECRET + "()")
        .replace(
            "assert gate() == 'ok'",
            "print('OUTPUT_CANARY')\n    assert gate() == 'wrong'",
        )
    )
    for flags in [[], ["--json"]]:
        output = _run(capsys, VERIFY + VIEW + flags, 1)
        assert (
            "failed" in output
            and "OUTPUT_CANARY" not in output
            and SECRET not in output
        )


def test_report_reads_are_passive_and_reject_live_content_drift(
    project, capsys, monkeypatch
):
    stub = project.parent / "python"
    stub.write_text(
        f'#!/bin/sh\ntouch "{project.parent}/probe"\nexec "{sys.executable}" "$@"\n'
    )
    stub.chmod(0o755)
    stub = project.parent / "uv"
    stub.write_text("#!/bin/sh\ntouch invoked\nexit 1\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(project.parent) + ":" + os.environ["PATH"])
    other = project.parent / "python3"
    other.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    other.chmod(0o755)
    Path("src/peer.py").write_text(
        Path("src/gate.py").read_text().replace("gate", "peer")
    )
    Path("tests/test_peer.py").write_text(
        Path("tests/test_gate.py").read_text().replace("gate", "peer")
    )
    Path("manifests/peer.manifest.yaml").write_text(
        Path(M).read_text().replace("gate", "peer").replace("python -m", "python3 -m")
    )
    _save(project, capsys)
    args = READ + ["--report", str(project)]

    def inspect(code):
        probe = project.parent / "probe"
        probe.unlink(missing_ok=True)

        def snapshot():
            return {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}

        before = snapshot()
        _run(capsys, args, code)
        assert not probe.exists() and before == snapshot()

    inspect(0)
    original = other.read_bytes()
    other.write_bytes(original + b"# changed\n")
    inspect(2)
    other.write_bytes(original)
    with monkeypatch.context() as changed:
        changed.setenv(
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
            "0" if os.getenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == "1" else "1",
        )
        inspect(2)
    Path("tests/test_gate.py").write_text(
        Path("tests/test_gate.py").read_text() + "\nopen('changed','w').close()\n"
    )
    inspect(2)
    _save(project, capsys)
    inspect(2)
    assert not Path("invoked").exists()
    # The wrapper stays fixed while the interpreter it launches changes.
    Path("tests/test_gate.py").write_text(
        Path("tests/test_peer.py").read_text().replace("peer", "gate")
    )
    Path("uv.lock").touch()
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    bindir = Path(".venv/bin")
    bindir.mkdir(parents=True)
    for name in ("python", "python3"):
        tool = bindir / name
        tool.write_bytes(original)
        tool.chmod(0o755)
    stub.write_text('#!/bin/sh\nshift\nexec ".venv/bin/$@"\n')
    _save(project, capsys)
    inspect(0)
    (bindir / "python").write_bytes(original + b"# changed\n")
    inspect(2)


def test_unreadable_fingerprint_preserves_live_verdict_and_packet(
    project, capsys, monkeypatch
):
    denied = Path("ignored.data").resolve()
    denied.write_bytes(b"private")
    original = Path.open

    def read_with_denial(path, *args, **kwargs):
        if path.resolve() == denied:
            raise PermissionError(SECRET)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", read_with_denial)
    assert _save(project, capsys)["provenance"] is None
    _run(capsys, READ + ["--report", str(project)], 2)
    Path("src/gate.py").write_text(
        "def gate() -> str:\n    value = 'bad'\n    return value\n"
    )
    packet = project.parent / "failure.json"
    output = _run(capsys, VERIFY + VIEW + ["--json", "--packet", str(packet)], 1)
    assert json.loads(output)["success"] is False
    assert packet.is_file() and json.loads(packet.read_text())["exit_code"] == 1
    monkeypatch.setattr(Path, "open", original)
    packet.unlink()
    test = Path("tests/test_gate.py")
    test.write_text(
        test.read_text()
        + f"\nfrom pathlib import Path\nPath({M!r}).unlink(missing_ok=True)\n"
    )
    output = _run(capsys, VERIFY + VIEW + ["--json", "--packet", str(packet)], 1)
    assert (
        not Path(M).exists() and json.loads(output)["obligations"]["provenance"] is None
    )
    assert json.loads(packet.read_text())["exit_code"] == 1
