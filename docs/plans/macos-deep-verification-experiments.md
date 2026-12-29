# Can MAID collect trustworthy evidence in a single process on macOS?

**All 23 focused tests passed on macOS with the packaged implementation.**
The earlier experiments matched all 16 signal checks and all 32 MAID stage
checks. A catchable process limit produced false passes in the Linux comparison.

## Native implementation check

On December 23, 2026, the user ran the following command from the extracted
revision 4 package based on v2.30.1. The packaged Python files match the
development worktree.

```sh
PYTHONPATH="$PWD" uv run --no-project --python 3.12 --with 'jsonschema>=4.25.1' --with pyyaml --with ruamel-yaml --with pytest==8.4.2 --with pytest-xdist==3.8.0 --with coverage==7.13.1 --with pytest-cov==7.0.0 python -m pytest -q tests
```

Pytest reported **23 passed in 12.34 seconds** with no skips. The suite
exercised the native process-launch denial, exact coverage, knockout,
timeouts, and ten cancellation cases. It also used a fake executable to
simulate sandbox failures. The assessed 11-stage deep CLI run passed on
Linux. A full macOS CLI run against the downstream branches remains unverified.

## Linux comparison

Ran as a non-root user on Linux arm64, Python 3.12.16, at e6afac19.
The execution, runtime command and knockout modules match v2.29.4.
These Linux measurements cover synthetic pytest projects
with one declared function. They do not establish results for downstream PRs,
the entire deep profile, grouped evidence, or native macOS.

The probe uses real MAID coverage collection, mutation and restore logic.
It replaces the two command launch adapters only within the experiment.
Each command runs directly with a timeout. The unrestricted adapter matched
the stock Linux supervisor on all 16 stage verdicts and error lists.
The two experimental policies apply only inside child processes.

- **Limit** sets both RLIMIT_NPROC limits to zero before exec. A non-root
  process cannot raise the hard limit in this experiment.
- **Kill** uses Linux seccomp to terminate the worker on a process clone.
  It permits thread clones and returns ENOSYS for clone3 so libc can fall
  back to clone. This models a signal outcome for these fixtures. Direct
  clone3 callers could handle ENOSYS, so this filter is unsuitable for
  production enforcement.

## Linux results

Each cell gives coverage followed by knockout. E710 means the function was
unexecuted, E711 means the mutation survived, and E712 indicates a knockout
harness failure. Coverage worker termination here produced both E900 and E710.

| Test behavior | Unrestricted | Limit | Kill |
| --- | --- | --- | --- |
| Assert the return value | Pass / Pass | Pass / Pass | Pass / Pass |
| Import without calling | E710 / E711 | E710 / E711 | E710 / E711 |
| Catch the mutation | Pass / E711 | Pass / E711 | Pass / E711 |
| Launch a subprocess after assertion | Pass / Pass | E900 / E712 | E900+E710 / E712 |
| Start a thread after assertion | Pass / Pass | E900 / E712 | Pass / Pass |
| Launch only after catching the mutation | Pass / E711 | Pass / **false pass** | Pass / E712 |
| Call target only if launch fails | E710 / E711 | **false pass / false pass** | E900+E710 / E712 |
| Convert mutation-only launch error to assertion failure | Pass / E711 | Pass / **false pass** | Pass / E712 |

The mutation-only cases explain why the worker exit status matters.
A denied subprocess changed baseline, mutant and restored exits from
0, 0 (no restore run needed) to 0, 1, 0. MAID correctly interpreted
the latter as detection under its existing contract. The signal model
produced 0, -31, 0 and MAID rejected the run. Looking for an OS error
in pytest text would miss the case that converted the error to an assertion.

Direct fork, posix_spawn and a new-session launch succeeded in the control,
raised EAGAIN under the limit and terminated with SIGSYS under the filter.
A sleeping worker timed out with MAID exit -1 in each mode. An additional
Python audit hook saw subprocess.Popen but missed a direct libc fork via
ctypes under the limit. A Python event list cannot establish completeness.

## Native signal probe

A user ran the standalone probe on Darwin 27.2.1 arm64 with Python 3.9.6.
All eight unrestricted controls exited 0. Under the profile below, startup
and threading exited 0. Python fork, native libc fork, posix_spawn, detached
launch, launch from a thread and a launch inside an OSError handler all
returned -9 to the parent. The probe also required a startup marker so a
launcher failure alone could not satisfy the signal check.

## Native MAID stage results

The user ran `uv run --no-project --python 3.12 maid-macos-stages.py` on
Darwin 27.2.1 arm64 with Python 3.12.16 and MAID Runner 2.29.4. Each of
eight synthetic projects ran coverage and knockout with and without the
sandbox. All 32 reports and worker exit sequences matched expectations.
The unrestricted and sandbox columns match the Linux table's Unrestricted
and Kill verdicts respectively. On Darwin the termination status was -9.

| Darwin sandbox case | Coverage | Knockout | Knockout exits |
| --- | --- | --- | --- |
| Direct assertion or threaded work | Pass | Pass | 0, 1, 0 |
| Import only | E710 | E711 | 0, 0 |
| Catch mutation | Pass | E711 | 0, 0 |
| Launch on baseline or use fallback on launch error | E900 + E710 | E712 | -9 |
| Launch only on mutation, including masked error | Pass | E712 | 0, -9, 0 |

The last row is decisive. Baseline and restored tests passed, but the
terminated mutant counted as a harness failure. No blocked launch earned
credit as a detected mutation. Exit -9 alone cannot identify the cause
of an arbitrary worker termination.

The probe substituted the launch adapter at two call sites and used real
coverage and knockout logic. It disabled pytest plugin autoload, cleared
pytest options and plugins, and removed VIRTUAL_ENV in the probe process.
Stock MAID 2.29.4 still rejects strict Darwin execution. No downstream PR
or full deep CLI run was tested.

## Native decision gate

Apple's [fork implementation](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_fork.c)
checks the process limit for non-root users. Its
[spawn implementation](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_exec.c)
also calls fork1. The [historical sandbox guide](https://venam.net/blog/assets/access_control/Apple-Sandbox-Guide-v1.0.pdf)
describes process-fork and send-signal. The macOS branch below uses the
same profile as the native probe. A missing tool, rejected policy, ordinary positive exit,
catchable denial or a surviving child rules out that configuration.

The implementation checks the policy before strict launches. On Darwin
it selects exact coverage and bypasses persistent coverage and knockout
caches. Linux keeps its existing supervisor. Applications with custom
signal handlers remain responsible for cancellation.

## Reproduce the native stage checks

Save the following block as `maid-macos-stages.py` and run the uv command
above. The embedded dependency metadata selects the tested versions.

<details>
<summary>Standalone MAID 2.29.4 stage probe</summary>

```py
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["maid-runner==2.29.4", "pytest==9.2.0", "coverage==7.18.0"]
# ///
import platform, os
from importlib.metadata import version

print(
    platform.system(),
    platform.mac_ver()[0],
    platform.machine(),
    platform.python_version(),
    "MAID",
    version("maid-runner"),
    flush=True,
)
if not os.getuid() or not os.geteuid():
    raise SystemExit("Use an ordinary account")
os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
os.environ.pop("PYTEST_ADDOPTS", None)
os.environ.pop("PYTEST_PLUGINS", None)
os.environ.pop("VIRTUAL_ENV", None)
import sys, tempfile
from pathlib import Path
from unittest.mock import patch
from maid_runner.core import knockout as ko, _runtime_command_executor as rt
from maid_runner.core.manifest import load_manifest
from maid_runner.core.artifact_coverage import run_artifact_coverage
from maid_runner.core._test_command_execution import (
    _run_test_command_legacy,
    _test_command_environment,
)
from maid_runner.core.types import TestStream
import time


def _write_project(
    root: Path,
    *,
    source: str,
    test: str,
    artifacts: list[dict],
) -> Path:
    src_dir = root / "src"
    tests_dir = root / "tests"
    manifests_dir = root / "manifests"
    src_dir.mkdir()
    tests_dir.mkdir()
    manifests_dir.mkdir()
    (src_dir / "__init__.py").write_text("")
    (src_dir / "target.py").write_text(source.lstrip())
    (tests_dir / "test_target.py").write_text(test.lstrip())
    manifest_path = manifests_dir / "target.manifest.yaml"
    manifest_path.write_text(
        _manifest_text(artifacts),
    )
    return manifest_path


def _manifest_text(artifacts: list[dict]) -> str:
    artifact_lines = []
    for artifact in artifacts:
        artifact_lines.append(f"        - kind: {artifact['kind']}")
        artifact_lines.append(f"          name: {artifact['name']}")
        if "of" in artifact:
            artifact_lines.append(f"          of: {artifact['of']}")
        if "type" in artifact:
            artifact_lines.append(f"          type: {artifact['type']}")
    rendered_artifacts = "\n".join(artifact_lines)
    return f"""schema: "2"
goal: "Cover target"
type: feature
created: "2026-06-10T00:00:00Z"
files:
  edit:
    - path: src/target.py
      artifacts:
{rendered_artifacts}
  read:
    - tests/test_target.py
validate:
  - python -m pytest -q tests/test_target.py
"""


fixture = _write_project
kill_filter = """
import ctypes as c, os, sys, resource
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
s=c.CDLL("libseccomp.so.2")
s.seccomp_init.restype=c.c_void_p
ctx=c.c_void_p(s.seccomp_init(0x7fff0000))
assert ctx.value
class Compare(c.Structure):
    _fields_=[("arg",c.c_uint),("op",c.c_uint),("mask",c.c_uint64),("value",c.c_uint64)]
for name in (b"clone",b"clone3",b"fork",b"vfork"):
    nr=s.seccomp_syscall_resolve_name(name)
    if nr<0: continue
    action=0x50026 if name==b"clone3" else 0x80000000
    cond=Compare(0,7,0x10000,0) if name==b"clone" else None
    assert s.seccomp_rule_add_array(ctx,action,nr,int(cond is not None),c.byref(cond) if cond else None)==0
assert s.seccomp_load(ctx)==0
os.execvp(sys.argv[1],sys.argv[1:])
"""
policy = "(version 1)(allow default)(deny process-fork (with send-signal SIGKILL))"


def execute(command, *, cwd, environment_overrides=None, environment_removals=(), **kw):
    env = _test_command_environment()
    for key in environment_removals:
        env.pop(key, None)
    env.update(environment_overrides or {})
    if restricted == "kill" and sys.platform == "darwin":
        command = ("/usr/bin/sandbox-exec", "-p", policy, *command)
    elif restricted:
        wrapper = kill_filter
        command = (sys.executable, "-IS", "-c", wrapper, *command)
    result = _run_test_command_legacy(
        command,
        cwd=cwd,
        timeout=kw.get("timeout", 15),
        manifest_slug="probe",
        stream=TestStream.IMPLEMENTATION,
        env=env,
        start=time.monotonic(),
    )
    calls.append(result.exit_code)
    return result


cases = {
    "hit": "assert target() == 1",
    "miss": "assert callable(target)",
    "caught": "try: target()\n    except NotImplementedError: pass",
    "spawn": "assert target() == 1\n    subprocess.run([sys.executable,'-c','pass'],check=True)",
    "thread": "assert target() == 1\n    t=threading.Thread(target=lambda:None); t.start(); t.join()",
    "mutant_spawn": "try: target()\n    except NotImplementedError: subprocess.run([sys.executable,'-c','pass'],check=True)",
}
cases.update(
    {
        "fallback": "try: subprocess.run([sys.executable,'-c','pass'],check=True)\n    except OSError: assert target() == 1",
        "masked": "try: target()\n    except NotImplementedError:\n        try: subprocess.run([sys.executable,'-c','pass'],check=True)\n        except OSError: ok=False\n        else: ok=True\n        assert ok",
    }
)
if sys.platform not in ("linux", "darwin") or not __debug__:
    raise SystemExit("Use normal Python on Linux or macOS")
killed = -9 if sys.platform == "darwin" else -31
failed = []
count = 0


def expected(name, fn):
    if restricted and name in ("spawn", "fallback"):
        return (["E900", "E710"] if fn == run_artifact_coverage else ["E712"]), [killed]
    if fn == run_artifact_coverage:
        return (["E710"] if name in ("miss", "fallback") else []), [0]
    if restricted and name in ("masked", "mutant_spawn"):
        return ["E712"], [0, killed, 0]
    if name in ("miss", "caught", "mutant_spawn", "masked", "fallback"):
        return ["E711"], [0, 0]
    return [], [0, 1, 0]


with patch.object(rt, "_run_test_command", execute), patch.object(
    ko, "_run_test_command", execute
):
    for restricted in ("", "kill"):
        for name, body in cases.items():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = fixture(
                    root,
                    source="def target():\n    return 1\n",
                    test="import subprocess,sys,threading\nfrom src.target import target\ndef test_target():\n    "
                    + body
                    + "\n",
                    artifacts=[dict(kind="function", name="target")],
                )
                manifest = load_manifest(path)
                calls = []
                for fn in (run_artifact_coverage, ko.run_knockout):
                    report = fn(manifest, root)
                    if not calls: raise SystemExit(str(report.errors))
                    errors = [e.code.value for e in report.errors]
                    ok = (errors, calls) == expected(
                        name, fn
                    ) and report.success == bool(not errors)
                    count += 1
                    label = (restricted or "control", name, fn.__name__)
                    if not ok:
                        failed.append(label)
                    print(*label, errors, calls, "OK" if ok else "FAIL", flush=True)
                    calls = []
if failed or count != 32:
    raise SystemExit(f"Unexpected outcomes: {failed}")
print("32/32 stage checks matched on", platform.system())
```

</details>

## Reproduce the original worktree experiment

From this worktree with development dependencies installed, run the following
as a regular user. The Linux comparison requires libseccomp.so.2. The probe
creates disposable fixtures and runs only their synthetic commands.

```sh
sed -n '/^```python$/,/^```$/p' docs/plans/macos-deep-verification-experiments.md | sed '1d;$d' | uv run python -
```

<details>
<summary>Experiment source</summary>

```python
import sys, tempfile, runpy
from pathlib import Path
from unittest.mock import patch
from maid_runner.core import knockout as ko, _runtime_command_executor as rt
from maid_runner.core.manifest import load_manifest
from maid_runner.core.artifact_coverage import run_artifact_coverage
from maid_runner.core._test_command_execution import (
    _run_test_command_legacy,
    _test_command_environment,
)
from maid_runner.core.types import TestStream
import time

fixture = runpy.run_path("tests/core/test_artifact_coverage.py")["_write_project"]
limit = """
import os, resource, sys
if not os.getuid() or not os.geteuid(): sys.exit(125)
resource.setrlimit(resource.RLIMIT_NPROC,(0,0))
if resource.getrlimit(resource.RLIMIT_NPROC)!=(0,0): sys.exit(125)
os.execvp(sys.argv[1],sys.argv[1:])
"""


kill_filter = """
import ctypes as c, os, sys, resource
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
s=c.CDLL("libseccomp.so.2")
s.seccomp_init.restype=c.c_void_p
ctx=c.c_void_p(s.seccomp_init(0x7fff0000))
assert ctx.value
class Compare(c.Structure):
    _fields_=[("arg",c.c_uint),("op",c.c_uint),("mask",c.c_uint64),("value",c.c_uint64)]
for name in (b"clone",b"clone3",b"fork",b"vfork"):
    nr=s.seccomp_syscall_resolve_name(name)
    if nr<0: continue
    action=0x50026 if name==b"clone3" else 0x80000000
    cond=Compare(0,7,0x10000,0) if name==b"clone" else None
    assert s.seccomp_rule_add_array(ctx,action,nr,int(cond is not None),c.byref(cond) if cond else None)==0
assert s.seccomp_load(ctx)==0
os.execvp(sys.argv[1],sys.argv[1:])
"""
policy = "(version 1)(allow default)(deny process-fork (with send-signal SIGKILL))"


def execute(command, *, cwd, environment_overrides=None, environment_removals=(), **kw):
    env = _test_command_environment()
    for key in environment_removals:
        env.pop(key, None)
    env.update(environment_overrides or {})
    if restricted == "kill" and sys.platform == "darwin":
        command = ("/usr/bin/sandbox-exec", "-p", policy, *command)
    elif restricted:
        wrapper = limit if restricted == "limit" else kill_filter
        command = (sys.executable, "-IS", "-c", wrapper, *command)
    result = _run_test_command_legacy(
        command,
        cwd=cwd,
        timeout=kw.get("timeout", 15),
        manifest_slug="probe",
        stream=TestStream.IMPLEMENTATION,
        env=env,
        start=time.monotonic(),
    )
    calls.append(result.exit_code)
    return result


cases = {
    "hit": "assert target() == 1",
    "miss": "assert callable(target)",
    "caught": "try: target()\n    except NotImplementedError: pass",
    "spawn": "assert target() == 1\n    subprocess.run([sys.executable,'-c','pass'],check=True)",
    "thread": "assert target() == 1\n    t=threading.Thread(target=lambda:None); t.start(); t.join()",
    "mutant_spawn": "try: target()\n    except NotImplementedError: subprocess.run([sys.executable,'-c','pass'],check=True)",
}
cases.update(
    {
        "fallback": "try: subprocess.run([sys.executable,'-c','pass'],check=True)\n    except OSError: assert target() == 1",
        "masked": "try: target()\n    except NotImplementedError:\n        try: subprocess.run([sys.executable,'-c','pass'],check=True)\n        except OSError: ok=False\n        else: ok=True\n        assert ok",
    }
)
if sys.platform not in ("linux", "darwin") or not __debug__:
    raise SystemExit("Use normal Python on Linux or macOS")
with patch.object(rt, "_run_test_command", execute), patch.object(
    ko, "_run_test_command", execute
):
    for restricted in ("", "limit", "kill"):
        for name, body in cases.items():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = fixture(
                    root,
                    source="def target():\n    return 1\n",
                    test="import subprocess,sys,threading\nfrom src.target import target\ndef test_target():\n    "
                    + body
                    + "\n",
                    artifacts=[dict(kind="function", name="target")],
                )
                manifest = load_manifest(path)
                calls = []
                for fn in (run_artifact_coverage, ko.run_knockout):
                    report = fn(manifest, root)
                    print(
                        restricted or "control",
                        name,
                        fn.__name__,
                        report.success,
                        [e.code.value for e in report.errors],
                        calls,
                        flush=True,
                    )
                    if not calls:
                        raise RuntimeError("no worker")
                    calls = []

for restricted in ("", "limit", "kill"):
    for name, action in {
        "fork": "pid=os.fork(); os._exit(0) if not pid else os.waitpid(pid,0)",
        "spawn": "os.waitpid(os.posix_spawn('/usr/bin/true',['true'],os.environ),0)",
        "detached": "subprocess.run([sys.executable,'-c','pass'], start_new_session=True,check=True)",
        "raise_limit": (
            "import resource as r; r.setrlimit(r.RLIMIT_NPROC,(1,1))"
            if restricted == "limit"
            else "pass"
        ),
        "timeout": "import time; time.sleep(5)",
    }.items():
        if name == "raise_limit" and restricted != "limit":
            continue
        result = execute(
            (sys.executable, "-c", "import os, sys, subprocess; " + action),
            cwd=Path.cwd(),
            timeout=1,
        )
        print(
            restricted or "control",
            name,
            result.exit_code,
            result.stderr.strip().splitlines()[-1:],
        )
```

</details>
