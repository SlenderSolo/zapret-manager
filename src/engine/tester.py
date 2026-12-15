from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Self

import config
from src import service_manager, ui
from src.utils import TokenBucket, is_process_running

from .network_utils import CurlRunner, CurlTestResult, DNSCache
from .strategy import Strategy
from .winws_manager import WinwsError, WinwsManager

TEST_SPECS = {
    "http": {"title": "HTTP", "test_params": {"port": 80}},
    "https_tls12": {"title": "HTTPS (TLS 1.2)", "test_params": {"port": 443, "tls_version": "1.2"}},
    "https_tls13": {"title": "HTTPS (TLS 1.3)", "test_params": {"port": 443, "tls_version": "1.3"}},
    "http3": {"title": "HTTP/3 (QUIC)", "test_params": {"port": 443, "http3_only": True}},
}


def check_prerequisites(*extra_files: Path | None) -> bool:
    """Validates winws/curl plus extra required files and stops any active Zapret process."""
    ui.print_header("Checking prerequisites")

    for path in (config.WINWS_PATH, config.CURL_PATH, *(p for p in extra_files if p)):
        if not path.exists():
            ui.print_err(f"Required file not found: '{path}'.")
            return False

    ui.print_ok("All required files found.")

    process_name = config.WINWS_PATH.stem
    if is_process_running(process_name):
        ui.print_warn("Active Zapret process detected.")
        if not ui.ask_yes_no("Terminate it before starting?", default_yes=True):
            ui.print_err(f"Cannot continue while '{process_name}' is running.")
            return False

        if not service_manager.stop():
            ui.print_err(f"Failed to terminate '{process_name}'. Please close it manually.")
            return False

        ui.print_ok("Zapret terminated.")

    return True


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
            with self.winws_manager.run(winws_cmd):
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
    """Context manager holding shared resources for running tests."""

    def __init__(self):
        self.dns_cache = DNSCache(ttl=config.DNS_CACHE_TTL)
        self.rate_limiter = TokenBucket(config.TOKEN_BUCKET_CAPACITY, config.TOKEN_BUCKET_REFILL_RATE)
        self.curl_runner = CurlRunner(self.dns_cache, self.rate_limiter)
        self.winws_manager = WinwsManager(str(config.WINWS_PATH), str(config.BIN_DIR))
        self.executor = ThreadPoolExecutor(max_workers=config.CURL_MAX_WORKERS)
        self.strategy_tester = StrategyTester(self.curl_runner, self.winws_manager, self.executor)

    def test_domains(self, domains: Sequence[str], test_key: str) -> Iterator[CurlTestResult]:
        """Configures allowed redirect domains and tests all domains in parallel without Fail-Fast."""
        self.curl_runner.set_allowed_domains(domains)
        test_func = partial(self.curl_runner.perform_test, **TEST_SPECS[test_key]["test_params"])
        return self.executor.map(test_func, domains)

    def close(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def print_test_item(label: str, text: str) -> int:
    """Prints a labeled test item line and returns the result indent width."""
    print(f"\n  {ui.style(label, ui.Fore.GRAY)}  {text}")
    return len(label) + 2


def print_test_result(
    indent: int,
    res: StrategyTestResult,
    *,
    use_avg: bool = False,
    note: str = "",
    note_color: str = ui.Fore.GRAY,
) -> None:
    """Prints an aligned PASS/FAIL result line under a test item."""
    pad = " " * indent
    if res.success:
        badge = ui.style("PASS", ui.Fore.GREEN)
        avg_suffix = ui.style(" avg", ui.Fore.GRAY) if use_avg else ""
        note_suffix = f"  {ui.style('·', ui.Fore.GRAY)} {ui.style(note, note_color)}" if note else ""
        print(f"  {pad}{badge}  {res.avg_time:.3f}s{avg_suffix}{note_suffix}")
    else:
        badge = ui.style("FAIL", ui.Fore.RED)
        err_color = ui.Fore.RED if res.is_winws_error else ui.Fore.YELLOW
        print(f"  {pad}{badge}  {ui.style(res.error_msg, err_color)}")


def run_strategy_batch(
    runtime: TestRuntime,
    strategies: Sequence[Strategy],
    domains: list[str],
    test_type: str,
    repeats: int = 1,
    ipset_path: Path | None = None,
    *,
    mark_best: bool = False,
) -> Iterator[tuple[Strategy, StrategyTestResult]]:
    """Tests strategies sequentially with aligned progress output, yielding (strategy, result)."""
    test_params = TEST_SPECS[test_type]["test_params"]
    total = len(strategies)
    num_w = len(str(total))
    use_avg = len(domains) > 1 or repeats > 1
    best_time = float("inf")

    for i, strategy in enumerate(strategies, 1):
        indent = print_test_item(f"{i:>{num_w}}/{total}", strategy.name)
        res = runtime.strategy_tester.test_strategy(domains, strategy, test_params, repeats, ipset_path)
        is_best = mark_best and res.success and res.avg_time < best_time
        if is_best:
            best_time = res.avg_time
        print_test_result(
            indent,
            res,
            use_avg=use_avg,
            note="best" if (is_best and total > 1) else "",
            note_color=ui.Fore.ACCENT,
        )
        yield strategy, res
