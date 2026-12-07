import subprocess
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress


class WinwsError(Exception):
    """Raised when winws.exe fails to start or crashes on initialization."""


class WinwsManager:
    """Manages winws.exe process lifecycle with per-run isolated state."""

    _SUCCESS_MARKER = b"windivert initialized. capture is started."

    def __init__(self, winws_path: str, bin_dir: str):
        self.winws_path = winws_path
        self.bin_dir = bin_dir

    @contextmanager
    def run(self, params: Sequence[str], timeout: float = 5.0) -> Generator[subprocess.Popen[bytes]]:
        """Starts winws.exe, waits for readiness, yields the process, and guarantees cleanup."""
        try:
            proc = subprocess.Popen(
                [self.winws_path, *params],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
                cwd=self.bin_dir,
            )
        except OSError as e:
            raise WinwsError(f"Failed to start winws: {e}") from e

        ready = threading.Event()
        crashed = False
        stderr_lines: list[str] = []

        def monitor_stdout(stream) -> None:
            try:
                with stream:
                    for line in iter(stream.readline, b""):
                        if not ready.is_set() and self._SUCCESS_MARKER in line:
                            ready.set()
            except OSError:
                pass

        def monitor_stderr(stream) -> None:
            nonlocal crashed
            try:
                with stream:
                    for line in iter(stream.readline, b""):
                        if text := line.decode("utf-8", errors="replace").strip():
                            stderr_lines.append(text)
                            if not crashed:
                                crashed = True
                                ready.set()
                    if not ready.is_set():
                        crashed = True
                        ready.set()
            except OSError:
                pass

        stdout_thread = threading.Thread(target=monitor_stdout, args=(proc.stdout,), daemon=True)
        stderr_thread = threading.Thread(target=monitor_stderr, args=(proc.stderr,), daemon=True)

        def cleanup(wait_stderr: bool = False) -> None:
            with suppress(OSError):
                proc.terminate()
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=2.5)
            if wait_stderr and stderr_thread.is_alive():
                stderr_thread.join(timeout=0.5)

        try:
            stdout_thread.start()
            stderr_thread.start()

            is_ready = ready.wait(timeout=timeout)
            if not is_ready or crashed:
                if crashed and not stderr_lines:
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=0.2)
                exit_code = proc.poll()
                cleanup(wait_stderr=True)

                error_detail = "\n".join(stderr_lines)
                if not error_detail:
                    error_detail = (
                        f"Process exited with code {exit_code}"
                        if exit_code is not None
                        else f"Startup timed out after {timeout}s"
                    )
                raise WinwsError(f"Failed to start winws: {error_detail}")
        except WinwsError:
            raise
        except BaseException:
            cleanup()
            raise

        try:
            yield proc
        finally:
            cleanup()
