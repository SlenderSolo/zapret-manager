from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import config
from src import service_manager, ui
from src.utils import TokenBucket, is_process_running

from .network_utils import CurlRunner, CurlTestResult, DNSCache
from .strategy import Strategy
from .winws_manager import WinwsError, WinwsManager, running_winws

TEST_SPECS = {
    "http": {"title": "HTTP", "test_params": {"port": 80}},
    "https_tls12": {"title": "HTTPS (TLS 1.2)", "test_params": {"port": 443, "tls_version": "1.2"}},
    "https_tls13": {"title": "HTTPS (TLS 1.3)", "test_params": {"port": 443, "tls_version": "1.3"}},
    "http3": {"title": "HTTP/3 (QUIC)", "test_params": {"port": 443, "http3_only": True}},
}


class PrerequisiteError(Exception):
    """Raised when required files are missing or an active Zapret process cannot be terminated."""

    pass


def check_prerequisites(required_files: Iterable[Path]) -> None:
    """Validates required files and ensures no conflicting Zapret process is running."""
    ui.print_header("Checking prerequisites")

    for path in required_files:
        if not path.exists():
            raise PrerequisiteError(f"Required file not found: '{path}'.")

    ui.print_ok("All required files found.")

    process_name = config.WINWS_PATH.stem
    if is_process_running(process_name):
        ui.print_warn("Active Zapret process detected.")
        if not ui.ask_yes_no("Terminate it before starting?", default_yes=True):
            raise PrerequisiteError(f"Cannot continue while '{process_name}' is running.")

        if not service_manager.stop():
            raise PrerequisiteError(f"Failed to terminate '{process_name}'. Please close it manually.")

        ui.print_ok("Zapret terminated.")


@dataclass(slots=True)
class StrategyTestResult:
    """Result of a strategy test."""

    success: bool
    avg_time: float = -1.0
    error_msg: str = ""
    is_winws_error: bool = False


class StrategyTester:
    """Tests strategies with winws process management."""

    def __init__(self, curl_runner: CurlRunner, winws_manager: WinwsManager, executor: ThreadPoolExecutor):
        self.curl_runner = curl_runner
        self.winws_manager = winws_manager
        self.executor = executor

    def _run_pass(self, test_func: Callable[[str], CurlTestResult], domains: list[str]) -> tuple[float, str | None]:
        """Runs a single pass over domains with Fail-Fast. Returns (total_time, error_msg)."""
        futures = [self.executor.submit(test_func, d) for d in domains]
        pass_time = 0.0
        try:
            for future in as_completed(futures):
                result = future.result()
                if not result.success:
                    for f in futures:
                        f.cancel()
                    wait(futures)
                    output = f"Failed on '{result.domain}': {result.output}" if len(domains) > 1 else result.output
                    return 0.0, output.strip()
                pass_time += result.time_taken
        finally:
            for f in futures:
                f.cancel()

        return pass_time, None

    def test_strategy(
        self, domains: list[str], strategy: Strategy, test_params: dict, repeats: int, ipset_path: Path | None = None
    ) -> StrategyTestResult:
        """Tests a strategy with winws and Fail-Fast approach."""
        winws_cmd = strategy.build_command(domains, ipset_path)
        total_time = 0.0
        total_tests = len(domains) * repeats

        try:
            with running_winws(self.winws_manager, winws_cmd):
                test_func = partial(self.curl_runner.perform_test, **test_params)
                for _ in range(repeats):
                    pass_time, error = self._run_pass(test_func, domains)
                    if error is not None:
                        return StrategyTestResult(False, error_msg=error)
                    total_time += pass_time
        except WinwsError as e:
            return StrategyTestResult(False, error_msg=str(e).strip(), is_winws_error=True)

        avg_time = total_time / total_tests if total_tests > 0 else 0.0
        return StrategyTestResult(True, avg_time=avg_time)


class TestRuntime:
    """Lifecycle-managed bundle of DNS cache, rate limiter, curl, winws, and thread pool."""

    def __init__(self):
        self.dns_cache = DNSCache(ttl=config.DNS_CACHE_TTL)
        self.rate_limiter = TokenBucket(config.TOKEN_BUCKET_CAPACITY, config.TOKEN_BUCKET_REFILL_RATE)
        self.curl_runner = CurlRunner(self.dns_cache, self.rate_limiter)
        self.winws_manager = WinwsManager(str(config.WINWS_PATH), str(config.BIN_DIR))
        self.executor = ThreadPoolExecutor(max_workers=config.CURL_MAX_WORKERS)
        self.strategy_tester = StrategyTester(self.curl_runner, self.winws_manager, self.executor)

    def close(self) -> None:
        self.winws_manager.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def __enter__(self) -> "TestRuntime":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
