"""Offline distribution probes. Set MAID_SEMANTIC_INSTALLATIONS for live profiles."""

import base64
import csv
import hashlib
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
M = "manifests/math.manifest.yaml"


def _installation():
    path = os.environ.get("MAID_SEMANTIC_INSTALLATIONS")
    if not path:
        pytest.skip("prepare the three offline wheel profiles for acceptance")
    return Path(path).resolve()


def _probe(wheel, python, profile, expected):
    from tools.check_semantic_installation import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(
            ["--wheel", str(wheel), "--python", str(python), "--profile", profile]
        )
    assert code == expected, out.getvalue()[:800]
    report = json.loads(out.getvalue())
    assert report["success"] is (expected == 0) and len(out.getvalue()) < 8192
    return report


def _wheel():
    [wheel] = (_installation() / "dist").glob("*.whl")
    return wheel


def _profile(name):
    python = _installation() / name / "bin/python"
    report = _probe(_wheel(), python, name, 0)
    assert report["profile"] == name and "ts_semantic_worker.cjs" in str(
        report["resources"]
    )
    assert report["version"] and report["python"] == ".".join(
        map(str, sys.version_info[:3])
    )
    assert (
        set(report["extras"])
        == {
            "base": set(),
            "typescript": {"typescript"},
            "full": {"typescript", "svelte", "quality", "generated"},
        }[name]
    )
    return python


def _write(root, files, modules=True):
    for path, text in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    if modules:
        shutil.copytree(
            ROOT / "node_modules",
            root / "node_modules",
            symlinks=True,
            ignore=shutil.ignore_patterns(".vite", ".cache", ".vite-temp"),
        )
    return root


def _run(root, python, args, code=0, *, path=None):
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "PYTHONPATH",
            "PYTHONHOME",
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "NODE_OPTIONS",
        )
    }
    if python.parent != Path(sys.executable).parent:
        env["PATH"] = os.pathsep.join(
            entry
            for entry in os.environ["PATH"].split(os.pathsep)
            if entry and not Path(entry).resolve().is_relative_to(ROOT)
        )
    env.update(
        PATH=str(python.parent) + os.pathsep + (env["PATH"] if path is None else path),
        npm_config_offline="true",
        UV_OFFLINE="1",
    )
    result = subprocess.run(
        [str(python.parent / "maid"), *args],
        env=env,
        cwd=root,
        capture_output=True,
        text=True,
        timeout=160,
    )
    assert result.returncode == code, (result.stdout[-1200:], result.stderr[-400:])
    return json.loads(result.stdout) if "--json" in args else result.stdout


def _small():
    from tools.semantic_parity import typescript_parity_project

    files = typescript_parity_project("maximum")
    doc = yaml.safe_load(files[M])
    doc["files"]["create"][0]["artifacts"][0]["contract"]["domains"] = {
        n: dict(min=0, max=2) for n in "ab"
    }
    files[M] = yaml.safe_dump(doc)
    return files


def test_wheel_probe_rejects_missing_and_mismatched_resources(tmp_path):
    from tools.check_semantic_installation import main

    assert callable(main)
    empty = tmp_path / "empty.whl"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("unrelated", "mistake")
    assert _probe(empty, Path(sys.executable), "base", 2)["diagnostic"]
    damaged = tmp_path / "damaged.whl"
    name = "x.dist-info/entry_points.txt"
    with zipfile.ZipFile(damaged, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, "[console_scripts]\nmaid=example:main")
    data = bytearray(damaged.read_bytes())
    data[30 + len(name)] = 7  # invalid DEFLATE block type
    damaged.write_bytes(data)
    assert _probe(damaged, Path(sys.executable), "base", 2)["diagnostic"]
    if not os.environ.get("MAID_SEMANTIC_INSTALLATIONS"):
        return
    python = _profile("full")
    for i in (
        "typescript_program.py",
        "manifest.v2.schema.json",
        "ts_semantic_worker.cjs",
        "ts_semantic_compiler.cjs",
        "ts_compiler_resolver.cjs",
    ):
        altered = tmp_path / i / _wheel().name
        altered.parent.mkdir()
        with zipfile.ZipFile(_wheel()) as z, zipfile.ZipFile(altered, "w") as other:
            for name in z.namelist():
                other.writestr(name, z.read(name) + (b" " if name.endswith(i) else b""))
        assert _probe(altered, python, "full", 1)["diagnostic"] == "installed-bytes"


def _relocate(copy, profile, other=None):
    site = next((copy / "lib").glob("python*/site-packages"))
    record = next(site.glob("maid_runner-*.dist-info/RECORD"))
    script = copy / "bin/maid"
    previous = script.read_bytes()
    lines = 3 if previous.startswith(b"#!/bin/sh\n") else 1
    interpreter = other or copy / "bin/python"
    if " " in str(copy) or len(os.fsencode(interpreter)) > 125:
        from shlex import quote

        prefix = (
            "#!/bin/sh\n"
            + ("'" * 3)
            + "exec' "
            + quote(str(interpreter))
            + ' "$0" "$@"\n'
            + "' "
            + ("'" * 3)
            + "\n"
        )
    else:
        prefix = "#!" + str(interpreter) + "\n"
    data = os.fsencode(prefix) + previous.split(b"\n", lines)[-1]
    script.write_bytes(data)
    rows = list(csv.reader(record.read_text().splitlines()))
    for row in rows:
        if (site / row[0]).resolve() == script:
            row[1] = "sha256=" + base64.urlsafe_b64encode(
                hashlib.sha256(data).digest()
            ).decode().rstrip("=")
            row[2] = str(len(data))
    with record.open("w", newline="") as f:
        csv.writer(f).writerows(rows)
    _probe(_wheel(), copy / "bin/python", profile, 1 if other else 0)
    return site


def test_installed_cli_and_imports_must_come_from_the_selected_interpreter(tmp_path):
    from tools.check_semantic_installation import main

    assert callable(main)
    python = _profile("full")
    _probe(_wheel(), python, "base", 1)
    copy = tmp_path / "copy with spaces"
    shutil.copytree(python.parent.parent, copy, symlinks=True)
    # The copied entry point still starts the original interpreter.
    _probe(_wheel(), copy / "bin/python", "full", 1)
    _probe(_wheel(), Path(sys.executable), "full", 1)
    _relocate(copy, "full", other=python)
    site = _relocate(copy, "full")
    shadow = tmp_path / "shadow"
    shutil.copytree(ROOT / "maid_runner", shadow / "maid_runner")
    hook = site / "shadow.pth"
    hook.write_text(
        f"import sys; sys.flags.isolated or sys.path.insert(0,{str(shadow)!r})\n"
    )
    _probe(_wheel(), copy / "bin/python", "full", 1)
    hook.unlink()
    override = site / "maid_runner/cli/commands/_main"
    override.mkdir()
    shutil.copyfile(override.with_suffix(".py"), override / "__init__.py")
    _probe(_wheel(), copy / "bin/python", "full", 1)
    shutil.rmtree(override)
    _probe(_wheel(), copy / "bin/python", "full", 0)
    local = copy / "bin/maid_runner"
    shutil.copytree(ROOT / "maid_runner", local)
    _probe(_wheel(), copy / "bin/python", "full", 1)
    shutil.rmtree(local)
    coverage = site / "coverage/__init__.py"
    saved = coverage.read_bytes()
    coverage.unlink()
    _probe(_wheel(), copy / "bin/python", "full", 1)
    coverage.write_bytes(saved)
    _probe(_wheel(), copy / "bin/python", "full", 0)
    metadata = next(site.glob("maid_runner-*.dist-info/direct_url.json"))
    candidate = tmp_path / "alternate!+$ space" / _wheel().name
    candidate.parent.mkdir()
    shutil.copyfile(_wheel(), candidate)
    data = json.loads(metadata.read_text())
    data["url"] = (
        candidate.as_uri().replace("%21", "!").replace("%2B", "+").replace("%24", "$")
    )
    metadata.write_text(json.dumps(data))
    _probe(candidate, copy / "bin/python", "full", 0)
    with zipfile.ZipFile(_wheel()) as src, zipfile.ZipFile(candidate, "w") as target:
        for name in src.namelist():
            if name == "maid_runner/py.typed":
                continue
            content = src.read(name)
            if name.endswith(".dist-info/RECORD"):
                content = b"".join(
                    row
                    for row in content.splitlines(keepends=True)
                    if not row.startswith(b"maid_runner/py.typed,")
                )
            target.writestr(name, content)
    _probe(candidate, copy / "bin/python", "full", 1)
    for missing in ("METADATA", "WHEEL", "RECORD"):
        with (
            zipfile.ZipFile(_wheel()) as src,
            zipfile.ZipFile(candidate, "w") as target,
        ):
            for name in src.namelist():
                if not name.endswith(".dist-info/" + missing):
                    target.writestr(name, src.read(name))
        _probe(candidate, copy / "bin/python", "full", 2)
    shutil.copyfile(_wheel(), candidate)
    record = metadata.with_name("RECORD")
    contents = record.read_bytes()
    record.write_bytes(contents + b"x" * 132000 + b"\n")
    _probe(candidate, copy / "bin/python", "full", 2)
    record.write_bytes(contents)
    metadata.write_text("[]")
    assert _probe(_wheel(), copy / "bin/python", "full", 2)["diagnostic"]
    staging = tmp_path / "checkout"
    (staging / "tools").mkdir(parents=True)
    shutil.copyfile(
        ROOT / "tools/check_semantic_installation.py",
        staging / "tools/check_semantic_installation.py",
    )
    shutil.copytree(ROOT / "maid_runner", staging / "maid_runner")
    command = [
        sys.executable,
        "-I",
        str(staging / "tools/check_semantic_installation.py"),
        "--wheel",
        str(_wheel()),
        "--python",
        str(python),
        "--profile",
        "full",
    ]
    schema = staging / "maid_runner/schemas/manifest.v1.schema.json"
    original = schema.read_bytes()
    schema.write_bytes(original + b" ")
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert (
        result.returncode == 1
        and json.loads(result.stdout)["diagnostic"] == "candidate-bytes"
    )
    schema.write_bytes(original)
    (staging / "maid_runner/core/typescript_program.py").unlink()
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert (
        result.returncode == 1
        and json.loads(result.stdout)["diagnostic"] == "runtime-inventory"
    )


def test_base_python_check_succeeds_without_node_or_parser_extras(tmp_path):
    from tools.semantic_parity import python_parity_project

    python = _profile("base")
    files = python_parity_project("maximum")
    files["calc.py"] = "def maximum(a:int,b:int)->int:\n    return max(a,b)\n"
    _write(tmp_path, files, False)
    r = _run(tmp_path, python, ["verify", "--no-changed-scope", "--json"], path="")
    assert r["success"] and r["semantic_checks"][0]["evidence"]["checked"] == 65536
    copy = tmp_path.parent / (tmp_path.name + "-base")
    shutil.copytree(python.parent.parent, copy, symlinks=True)
    site = _relocate(copy, "base")
    (site / "watchdog.py").write_text("")
    assert _probe(_wheel(), copy / "bin/python", "base", 1)["diagnostic"] == "extras"


def test_installed_typescript_uses_local_compiler_and_packaged_worker(tmp_path):
    python = _profile("typescript")
    _write(tmp_path, _small())
    args = ["verify", "--no-changed-scope", "--json"]
    assert (
        _run(tmp_path, python, args)["semantic_checks"][0]["evidence"]["checked"] == 9
    )
    marker = tmp_path.parent / (tmp_path.name + "-install")
    bin_dir = marker.with_suffix(".tools")
    bin_dir.mkdir()
    for name in ("uv", "pip", "npm"):
        peer = bin_dir / name
        peer.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
        peer.chmod(0o755)
    shutil.rmtree(tmp_path / "node_modules/typescript")
    e = _run(
        tmp_path,
        python,
        args,
        1,
        path=os.pathsep.join(
            [
                str(bin_dir),
                str(ROOT / "node_modules/.bin"),
                str(Path(shutil.which("node")).parent),
                "/usr/bin",
                "/bin",
            ]
        ),
    )["semantic_checks"][0]["evidence"]
    assert not marker.exists()
    assert (
        not e["checked"]
        and not e["complete"]
        and e["diagnostic"] == "unsupported-target"
    )


def test_missing_parser_runtime_and_generator_block_their_own_requirements(tmp_path):
    from tools.semantic_parity import typescript_parity_project

    root = _write(tmp_path / "ordinary", _small())
    args = ["verify", "--no-changed-scope", "--json"]
    for name in ("base", "typescript"):
        python = _profile(name)
        if name == "base":
            data = _run(root, python, args, 1)
            assert "tree-sitter-typescript" in str(data)
        else:
            assert _installed_check(root, python, "normal") == "satisfied 9 None"
            assert (
                _installed_check(root, python, "missing-node")
                == "unsupported 0 unsupported-target"
            )
            generated = _write(
                tmp_path / "generated", typescript_parity_project("generated")
            )
            control = _run(generated, _profile("full"), args, 1)["semantic_checks"][0][
                "evidence"
            ]
            assert control["attempts"] == 1 and control["status"] == "failed"
            e = _run(generated, python, args, 1)["semantic_checks"][0]["evidence"]
            assert (
                e["status"] == "unsupported"
                and e["diagnostic"] == "missing-backend"
                and not e["attempts"]
            )
    component = _write(
        tmp_path / "component",
        {
            "tests/card.test.ts": "import Card from '../src/Card.svelte';import {it, expect} from 'vitest'; it('card',()=>expect(Card).toBeDefined());",
            "src/Card.svelte": "<script>let n=1;</script><p>{n}</p>",
            M: yaml.safe_dump(
                dict(
                    schema="2",
                    type="feature",
                    goal="render",
                    files=dict(
                        read=["tests/card.test.ts"],
                        edit=[
                            dict(
                                path="src/Card.svelte",
                                artifacts=[
                                    dict(
                                        kind="function",
                                        name="Card",
                                        returns="Svelte component instance",
                                    )
                                ],
                            )
                        ],
                    ),
                    validate=["npx vitest run tests/card.test.ts"],
                )
            ),
        },
        False,
    )
    assert _run(
        component,
        _profile("full"),
        ["validate", M, "--mode", "implementation", "--json"],
    )["success"]
    assert "tree-sitter-svelte" in str(
        _run(
            component, python, ["validate", M, "--mode", "implementation", "--json"], 2
        )
    )


def test_unsupported_supervision_cannot_produce_a_semantic_pass(tmp_path):
    python = _profile("full")
    _write(tmp_path, _small())
    assert _installed_check(tmp_path, python, "normal") == "satisfied 9 None"
    assert (
        _installed_check(tmp_path, python, "platform")
        == "unsupported 0 unsupported-target"
    )


def _installed_check(tmp_path, python, mode):
    script = """import sys
from maid_runner.core.typescript_evidence import run_typescript_check
from maid_runner.core.typescript_contract import prepare_typescript_contract
from maid_runner.core.manifest import load_manifest
from pathlib import Path
plan=prepare_typescript_contract('src/math.ts',load_manifest(Path('manifests/math.manifest.yaml')).files_create[0].artifacts[0])
if sys.argv[1]=='platform':sys.platform='unsupported'
e=run_typescript_check(Path.cwd(),'src/math.ts',plan,15,65536)
print(e.status,e.checked,e.diagnostic)
"""
    return subprocess.check_output(
        [python, "-I", "-c", script, mode],
        cwd=tmp_path,
        text=True,
        timeout=30,
        env=dict(os.environ, PATH="" if mode == "missing-node" else os.environ["PATH"]),
    ).strip()


def test_installation_checks_do_not_download_or_modify_the_checkout(tmp_path):
    from tools.check_semantic_installation import main

    assert callable(main)
    marker = tmp_path / "launched"
    for tool in ("uv", "pip", "npm", "node", "npx"):
        path = tmp_path / tool
        path.write_text(f'#!/bin/sh\necho yes > "{marker}"\nexit 1\n')
        path.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("PATH", str(tmp_path))
        mp.setenv("PYTHONPATH", str(ROOT))
        assert _probe(tmp_path / "missing.whl", Path(sys.executable), "full", 2)[
            "diagnostic"
        ]
        if os.environ.get("MAID_SEMANTIC_INSTALLATIONS"):
            _profile("full")
        assert not marker.exists()
