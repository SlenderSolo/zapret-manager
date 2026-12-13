from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

import config

from . import engine, ui

TestMode = Literal["domain", "ipset"]


@dataclass(frozen=True, slots=True)
class _ModeSpec:
    name: TestMode
    strategies_path: Path
    default_domain: str
    ipset_path: Path | None = None


_MODES: dict[TestMode, _ModeSpec] = {
    "domain": _ModeSpec("domain", config.STRATEGIES_PATH, config.DEFAULT_DOMAIN),
    "ipset": _ModeSpec("ipset", config.IP_STRATEGIES_PATH, config.DEFAULT_IPSET_DOMAIN, config.IPSET_PATH),
}


@dataclass(slots=True)
class _TestConfig:
    domains: list[str]
    repeats: int
    enabled_checks: list[str]
    ipset_path: Path | None = None

    @property
    def target_name(self) -> str:
        return self.ipset_path.name if self.ipset_path else ", ".join(self.domains)


@dataclass(slots=True)
class _ReportEntry:
    strategy: str
    time: float


def _select_domains(mode: _ModeSpec) -> list[str] | None:
    presets = engine.DomainPresetParser(config.DOMAIN_PRESETS_PATH).get_presets_for_mode(mode.name)
    preset = ui.ask_choice("Select domain preset", presets, label=lambda p: p.name)
    if not preset:
        return None

    if preset.name == "Custom":
        inp = ui.ask_input("Enter domain(s) separated by spaces", default=mode.default_domain)
        return inp.split()

    ui.print_info(f"Domains: {', '.join(preset.domains)}")
    return preset.domains


def _configure_test(mode: _ModeSpec) -> _TestConfig | None:
    """Interactive test configuration. Returns None if cancelled or invalid."""
    ui.print_header("Blockcheck Configuration")

    domains = _select_domains(mode)
    if not domains:
        return None

    repeats_input = ui.ask_input("Repeats per test", default="1")
    repeats = max(1, int(repeats_input)) if repeats_input.isdigit() else 1

    keys = list(engine.TEST_SPECS)
    enabled_checks = ui.ask_multi_choice(
        "Select protocols to check",
        keys,
        defaults=[config.DEFAULT_CHECKS.get(k, True) for k in keys],
        label=lambda k: engine.TEST_SPECS[k]["title"],
        require_non_empty=True,
    )
    if not enabled_checks:
        return None

    return _TestConfig(domains, repeats, enabled_checks, mode.ipset_path)


def _check_accessibility(runtime: engine.TestRuntime, domains: list[str], test_params: dict) -> list[str]:
    """Checks initial domain accessibility without DPI bypass and returns blocked domains."""
    ui.print_info("Checking initial accessibility...")
    blocked: list[str] = []

    test_func = partial(runtime.curl_runner.perform_test, **test_params)
    for result in runtime.executor.map(test_func, domains):
        if result.success:
            status = f"{ui.style('✓ ok', ui.Fore.GREEN)}     "
        else:
            status = ui.style("× blocked", ui.Fore.RED)
            blocked.append(result.domain)
        print(f"    {status}  {result.domain}")

    return blocked


def _run_test_suite(
    runtime: engine.TestRuntime,
    cfg: _TestConfig,
    test_key: str,
    strategies: list[engine.Strategy],
) -> Iterator[_ReportEntry]:
    """Runs strategy tests for a single protocol, yielding working results as they complete."""
    spec = engine.TEST_SPECS[test_key]
    ui.print_header(f"{spec['title']} · {cfg.target_name}")

    blocked = _check_accessibility(runtime, cfg.domains, spec["test_params"])
    if not blocked:
        ui.print_info("All sites are initially accessible, skipping bypass tests.")
        return

    if config.ONLY_BLOCKED_DOMAINS:
        domains_to_test = blocked
        ui.print_info(f"Domains to unblock: {ui.style(', '.join(blocked), bright=True)}")
    else:
        domains_to_test = cfg.domains

    ui.print_info(f"\nTesting {len(strategies)} strategies...")
    for strategy, res in engine.run_strategy_batch(
        runtime, strategies, domains_to_test, test_key, cfg.repeats, cfg.ipset_path
    ):
        if res.success:
            yield _ReportEntry(strategy.name, res.avg_time)


def _format_report_text(title: str, sections: list[tuple[str, list[_ReportEntry]]]) -> str:
    """Formats report sections as plain text for file output."""
    lines = [title, "=" * len(title), ""]
    for section_title, entries in sections:
        time_w = max(len(f"{e.time:.3f}s") for e in entries)
        lines.append(f"# {section_title} ({len(entries)} working, sorted by speed)")
        lines.extend(f"  {f'{entry.time:.3f}s':>{time_w}} | {entry.strategy}" for entry in entries)
        lines.append("")
    return "\n".join(lines)


def _print_and_save_report(
    results: dict[str, list[_ReportEntry]],
    target_name: str,
    dns_stats: dict[str, int],
    save_path: Path,
) -> None:
    """Prints test summary to console and saves it to file."""
    title = f"Summary · {target_name}"
    ui.print_header(title)

    sections = [
        (spec["title"], sorted(entries, key=lambda r: r.time))
        for key, spec in engine.TEST_SPECS.items()
        if (entries := results.get(key))
    ]
    if not sections:
        ui.print_warn(f"No working strategies found for {target_name}.")
        return

    sep = ui.style("│", ui.Fore.GRAY)

    for section_title, entries in sections:
        meta = f"· {len(entries)} working"
        print(f"\n  {ui.style(section_title, bright=True)} {ui.style(meta, ui.Fore.GRAY)}")
        time_w = max(len(f"{e.time:.3f}s") for e in entries)
        for entry in entries:
            time_col = f"{entry.time:.3f}s".rjust(time_w)
            print(f"    {time_col} {sep} {entry.strategy}")

    total = dns_stats["hits"] + dns_stats["misses"]
    if total > 0:
        hit_rate = dns_stats["hits"] / total * 100
        ui.print_info(f"\nDNS cache: {dns_stats['hits']} hits, {dns_stats['misses']} misses ({hit_rate:.1f}% hit rate)")

    try:
        save_path.write_text(_format_report_text(title, sections), encoding="utf-8")
        ui.print_ok(f"Report saved to: {save_path}")
    except OSError as e:
        ui.print_err(f"Failed to save summary report: {e}")


def run_blockcheck(mode: TestMode = "domain") -> None:
    """Interactive Blockcheck runner."""
    mode_spec = _MODES[mode]
    required_files = [config.WINWS_PATH, config.CURL_PATH, mode_spec.strategies_path]
    if mode_spec.ipset_path:
        required_files.append(mode_spec.ipset_path)
    if not engine.check_prerequisites(required_files):
        return

    cfg = _configure_test(mode_spec)
    if not cfg:
        return

    ui.print_header("Loading strategies")
    ui.print_info(f"Using strategies file: {mode_spec.strategies_path.name}")

    strategy_manager = engine.StrategyManager(mode_spec.strategies_path)
    strategies_by_key = {key: strategy_manager.get_strategies_for_test(key) for key in cfg.enabled_checks}
    for key, strategies in strategies_by_key.items():
        ui.print_info(f"Loaded {len(strategies)} strategies for {engine.TEST_SPECS[key]['title']}.")

    results: dict[str, list[_ReportEntry]] = {}
    with engine.TestRuntime() as runtime:
        runtime.curl_runner.set_allowed_domains(cfg.domains)
        try:
            for key, strategies in strategies_by_key.items():
                for entry in _run_test_suite(runtime, cfg, key, strategies):
                    results.setdefault(key, []).append(entry)
        except KeyboardInterrupt:
            ui.print_warn("\nStopped by user. Showing results for completed tests...")

        dns_stats = runtime.dns_cache.get_stats()

    _print_and_save_report(results, cfg.target_name, dns_stats, config.BASE_DIR / "result.txt")
