"""Precise impact selection pins the native packages of the Linux host it runs on."""

import hashlib
import json
from pathlib import Path
import platform
import sys

import pytest

from tests.core.test_compare_semantic_contracts import _commit
from tests.core.test_resolve_typescript_impact_imports import (
    LIVE,
    _incomplete,
    _project,
    _resolve,
)

_ARCH = {"x86_64": "x64", "aarch64": "arm64"}
NATIVE = ("@rolldown/binding-linux-{}-gnu", "lightningcss-linux-{}-gnu")
# Identities of clean npm installations of the committed lock.
PINS = {
    "x86_64": (
        "4b5b85e7fc6a989fc194a893059411106b4bb47eca6d2a57fdfbdd6a168a2d8a",
        "89a43cad673f49ec4ea39186104f1724f5dcee3d6d6a2998745278801d2f83cd",
    ),
    "aarch64": (
        "cfeedea9d30c6793eb50a6a7049a640219bb315f01fae814a9987cf8dd07e41c",
        "a4f2182d8f727fed207f294f074aa21686581ce217f96e708c7f5200766006b1",
    ),
}


def live(test):
    supported = sys.platform.startswith("linux") and platform.machine() in _ARCH
    reason = "Pinned native runner packages exist for Linux x64 and arm64"
    return LIVE(pytest.mark.skipif(not supported, reason=reason)(test))


TEST = "tests/entry.test.ts"


def _precise(root):
    return _resolve(root).edges == (("p.ts", TEST),)


def _vitest(root):
    source = "import {test} from 'vitest';import {x} from '../p.js';test('x',()=>x)"
    _project(root, {"p.ts": "export const x=1", TEST: source}, vitest=True)


def test_each_machine_has_its_own_pins_and_differs_only_in_native_packages(
    monkeypatch,
):
    from maid_runner.core.typescript_impact_resolution import _runner_closure

    root = Path(__file__).resolve().parents[2]
    packages = json.loads((root / "package-lock.json").read_text())["packages"]
    common = {}
    for machine, arch in _ARCH.items():
        monkeypatch.setattr(platform, "machine", lambda: machine)
        names, lock, install = _runner_closure()
        assert (lock, install) == PINS[machine]
        rows = {"node_modules/" + n: packages["node_modules/" + n] for n in names}
        digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode())
        assert digest.hexdigest() == lock
        native = {name.format(arch) for name in NATIVE}
        assert len(names) == len(set(names)) == 44 and native < set(names)
        common[machine] = set(names) - native
    assert common["x86_64"] == common["aarch64"]
    for machine in ("riscv64", ""):
        monkeypatch.setattr(platform, "machine", lambda: machine)
        names, lock, install = _runner_closure()
        assert (lock, install) == (None, None)
        # Nothing authenticates, yet widened runs still watch these packages.
        assert common["x86_64"] <= set(names)


@live
def test_this_linux_host_resolves_a_vitest_consumer_precisely(tmp_path):
    _vitest(tmp_path)
    assert _precise(tmp_path)


@live
def test_packages_of_another_machine_never_authenticate(tmp_path, monkeypatch):
    _vitest(tmp_path)
    assert _precise(tmp_path)
    [other] = set(_ARCH) - {platform.machine()}
    for machine in (other, "riscv64", ""):
        with monkeypatch.context() as mp:
            mp.setattr(platform, "machine", lambda: machine)
            assert _incomplete(_resolve(tmp_path)), machine
    assert _precise(tmp_path)


@live
def test_changed_native_packages_widen_in_the_install_and_in_history(tmp_path):
    _vitest(tmp_path)
    arch = _ARCH[platform.machine()]
    lock = tmp_path / "package-lock.json"
    good = lock.read_bytes()
    for name in NATIVE:
        package = "node_modules/" + name.format(arch)
        [binary] = (tmp_path / package).glob("*.node")
        original = binary.read_bytes()
        binary.unlink()
        binary.write_bytes(original + b"x")
        assert _incomplete(_resolve(tmp_path)), name
        binary.write_bytes(original)
        assert _precise(tmp_path)

        changed = json.loads(good)
        changed["packages"][package]["integrity"] = "sha512-other"
        lock.write_text(json.dumps(changed))
        commit = _commit(tmp_path)
        lock.write_bytes(good)
        assert _incomplete(_resolve(tmp_path, commit)), name
        assert _precise(tmp_path)
