"""One supervised batch per trusted TypeScript target, no property judgements."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import time
import json
from pathlib import Path
import re
import secrets
import tempfile

from .typescript_program import (
    TypeScriptProgram,
    _deadline,
    _identity,
    _launch,
    _node,
    _read_json,
    _remaining,
    _sha,
    _snapshot,
)

_WORKER = Path(__file__).with_name("ts_semantic_worker.cjs")
_REQUEST = 40 * 1024 * 1024
_RESPONSE = 4 * 1024 * 1024


def _encode(value, kind):
    if kind == "boolean" and type(value) is bool:
        return ["b", value]
    if kind == "number" and type(value) is int and abs(value) < 2**53:
        return ["i", str(value)]
    raise ValueError("Invalid TypeScript scalar")


def _decode(wire, kind):
    if type(wire) is list and len(wire) == 2:
        tag, value = wire
        if kind == "boolean" and tag == "b" and type(value) is bool:
            return value
        if (
            kind == "number"
            and tag == "i"
            and type(value) is str
            and re.fullmatch(r"0|-?[1-9][0-9]{0,15}", value)
            and abs(int(value)) < 2**53
        ):
            return int(value)
    raise ValueError("Invalid TypeScript result")


def _bytes(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _read_results(path, header, kind):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Missing TypeScript results")
    with path.open("rb") as stream:
        raw = stream.read(_RESPONSE + 1)
    if len(raw) > _RESPONSE:
        raise ValueError("Oversize response")
    data = _read_json(raw)
    if _bytes(data) != raw:
        raise ValueError("Noncanonical response")
    rows = data.pop("rows", None)
    if (
        _bytes(data) != _bytes(header)
        or type(rows) is not list
        or len(rows) != header["count"]
    ):
        raise ValueError("Mismatched response")
    results = []
    for i, row in enumerate(rows):
        if (
            type(row) is not list
            or len(row) != 2
            or type(row[0]) is not int
            or row[0] != i
        ):
            raise ValueError("Unexpected TypeScript case ID")
        results.append(_decode(row[1], kind))
    return tuple(results)


def _check_program(root, program):
    node = _node()
    inputs = dict(program.input_digests)
    contract = inputs.pop("@contract", None)
    if (
        program.runtime_path != str(node)
        or not contract
        or len(inputs) + 1 != len(program.input_digests)
        or program.source_digest != inputs.get(program.file_path)
        or _sha(program.emitted_js) != program.emit_digest
        or _identity(
            program.file_path,
            program.export_name,
            program.parameter_types,
            program.return_type,
            program.input_digests,
            program.runtime_version,
            program.compiler_version,
            program.emit_digest,
        )
        != program.execution_digest
    ):
        raise ValueError("Unbound TypeScript program")
    if tuple(sorted(inputs.items())) != _snapshot(root, program.file_path, node):
        raise OSError("typescript-input-drift")
    return node


def _request(program, cases):
    header = dict(
        version=1,
        nonce=secrets.token_hex(16),
        digest=program.execution_digest,
        count=len(cases),
    )
    rows = []
    for i, args in enumerate(cases):
        if type(args) is not tuple or len(args) != len(program.parameter_types):
            raise ValueError("Invalid TypeScript arguments")
        rows.append(
            [
                i,
                [
                    _encode(v, t)
                    for v, t in zip(args, program.parameter_types, strict=True)
                ],
            ]
        )
    packet = _bytes(
        dict(
            **header,
            rows=rows,
            source=program.emitted_js.decode(),
            emit=program.emit_digest,
            name=program.export_name,
            params=program.parameter_types,
            result=program.return_type,
        )
    )
    if len(packet) > _REQUEST:
        raise ValueError("Oversize request")
    return header, packet


@contextmanager
def _probe_session(root, program, deadline, limit):
    """Adaptive reduction uses one supervised process with fresh case contexts."""
    node = _check_program(root, program)
    worker_hash = _sha(_WORKER.read_bytes())
    with (
        tempfile.TemporaryDirectory(prefix="maid-ts-probes-") as tmp,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        folder = Path(tmp)
        request, response = folder / "request", folder / "response"
        command = (
            node,
            "--experimental-vm-modules",
            "--no-warnings",
            _WORKER,
            request,
            response,
            "reduce",
        )
        job = pool.submit(_launch, root, command, deadline, limit)

        def invoke(inputs):
            _remaining(deadline)
            header, packet = _request(program, (inputs,))
            staging = folder / "staging"
            staging.write_bytes(packet)
            staging.rename(request)
            while not response.exists():
                if job.done():
                    raise OSError("Incomplete TypeScript reduction")
                time.sleep(min(0.002, _remaining(deadline)))
            (value,) = _read_results(response, header, program.return_type)
            response.unlink()
            return value

        try:
            yield invoke
        finally:
            (folder / "request.stop").touch()
            job.result()
    _check_program(root, program)
    if worker_hash != _sha(_WORKER.read_bytes()):
        raise OSError("typescript-worker-drift")
    _remaining(deadline)


def run_typescript_cases(
    project_root: Path,
    program: TypeScriptProgram,
    cases: tuple[tuple[int | bool, ...], ...],
    timeout_seconds: float,
    output_limit_bytes: int,
) -> tuple[int | bool, ...]:
    """Return only complete ordered observations after process and identity checks."""
    deadline = _deadline(timeout_seconds, output_limit_bytes)
    root = project_root.resolve(strict=True)
    if type(cases) is not tuple or not 1 <= len(cases) <= 65536:
        raise ValueError("Invalid TypeScript batch")
    node = _check_program(root, program)
    worker_hash = _sha(_WORKER.read_bytes())
    header, packet = _request(program, cases)
    with tempfile.TemporaryDirectory(prefix="maid-ts-worker-") as tmp:
        req = Path(tmp) / "request"
        response = Path(tmp) / "response"
        req.write_bytes(packet)
        _launch(
            root,
            (
                node,
                "--experimental-vm-modules",
                "--no-warnings",
                _WORKER,
                req,
                response,
            ),
            deadline,
            output_limit_bytes,
        )
        results = _read_results(response, header, program.return_type)
    _check_program(root, program)
    if worker_hash != _sha(_WORKER.read_bytes()):
        raise OSError("typescript-worker-drift")
    _remaining(deadline)
    return results
