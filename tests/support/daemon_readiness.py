"""Wait for the test daemon to enter its request loop."""

from collections.abc import Callable
from pathlib import Path
import time


def wait_for_daemon(
    socket_path: Path, pid: int, request: Callable, timeout: float = 5.0
) -> None:
    """Only retry a missing socket or a listener still between bind and listen."""
    deadline = time.monotonic() + timeout
    ping = {"id": "startup", "method": "ping", "params": {}}
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            response = request(socket_path, ping, timeout=remaining)
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            continue
        if (
            response.get("id") != ping["id"]
            or response.get("ok") is not True
            or response.get("result", {}).get("pid") != pid
        ):
            raise RuntimeError(
                f"Unexpected startup ping from daemon {pid}: {response!r}"
            )
        return
    raise TimeoutError(
        f"Daemon {pid} startup timed out after {timeout}s at {socket_path}"
    )
