from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

import config

from . import engine, ui

TestMode = Literal["domain", "ipset"]


@dataclass(slots=True)
class _TestConfig:
    domains: list[str]
    ipset_path: Path | None
    repeats: int
    enabled_checks: list[str]


@dataclass(slots=True)
class _ReportEntry:
    strategy: str
    time: float


def _select_ipset() -> Path | None:
    ipsets = sorted(config.LISTS_DIR.glob("ipset*.txt")) if config.LISTS_DIR.exists() else []
    if not ipsets:
        ui.print_err("No ipset files found in the 'lists' directory.")
        return None

    selected = ui.ask_choice("Select IPSet to test:", [p.name for p in ipsets])
    return config.LISTS_DIR / selected if selected else None


def _select_domains(mode: TestMode) -> list[str] | None:
    parser = engine.DomainPresetParser(config.DOMAIN_PRESETS_PATH)
    presets = parser.get_presets_for_mode(mode)

    selected_name = ui.ask_choice("Select domain preset:", [p.name for p in presets])
    if not selected_name:
        return None

    preset = next(p for p in presets if p.name == selected_name)
    if preset.name == "Custom":
        default_domain = config.DEFAULT_DOMAIN if mode == "domain" else config.DEFAULT_IPSET_DOMAIN
        inp = input(f"Enter domain(s) to test, separated by spaces (default: {default_domain}): ")
        return inp.split() or [default_domain]

    ui.print_info(f"Using preset '{preset.name}' with domains: {', '.join(preset.domains)}")
    return preset.domains


def _configure_test(mode: TestMode) -> _TestConfig | None:
    """Interactive test configuration. Returns None if cancelled or invalid."""
    ui.print_header("Blockcheck Configuration")

    ipset_path: Path | None = None
    if mode == "ipset":
        ipset_path = _select_ipset()
        if not ipset_path:
            return None

    domains = _select_domains(mode)
    if not domains:
        return None

    repeats_input = input("How many times to repeat each test (default: 1): ").strip()
    repeats = int(repeats_input) if repeats_input.isdigit() and int(repeats_input) > 0 else 1

    enabled_checks = [
        key
        for key, spec in engine.TEST_SPECS.items()
        if ui.ask_yes_no(f"Check {spec['title']}?", default_yes=config.DEFAULT_CHECKS.get(key, True))
    ]
    if not enabled_checks:
        ui.print_warn("No protocols selected.")
        return None

    return _TestConfig(domains, ipset_path, repeats, enabled_checks)


def _check_accessibility(runtime: engine.TestRuntime, domains: list[str], test_params: dict) -> list[str]:
    """Checks initial domain accessibility without DPI bypass and returns blocked domains."""
    ui.print_info("- Checking initial accessibility without DPI bypass...")
    blocked: list[str] = []

    test_func = partial(runtime.curl_runner.perform_test, **test_params)
    for result in runtime.executor.map(test_func, domains):
        if result.success:
            status = ui.style("ACCESSIBLE", ui.Fore.GREEN)
        else:
            status = ui.style("BLOCKED", ui.Fore.RED)
            blocked.append(result.domain)
        print(f"  - {result.domain}: {status}")

    return blocked


def _run_test_suite(
    runtime: engine.TestRuntime,
    cfg: _TestConfig,
    strategy_manager: engine.StrategyManager,
    test_key: str,
    entries: list[_ReportEntry],
) -> None:
    """Runs strategy tests for a single protocol, appending working results as they complete."""
    spec = engine.TEST_SPECS[test_key]
    test_params = spec["test_params"]

    if cfg.ipset_path is not None:
        ui.print_header(f"Testing {spec['title'].upper()} for ipset: {cfg.ipset_path.name}")
        domains_to_test = cfg.domains
    else:
        ui.print_header(f"Testing {spec['title'].upper()} for domains: {', '.join(cfg.domains)}")
        blocked = _check_accessibility(runtime, cfg.domains, test_params)
        if not blocked:
            ui.print_info("All sites are initially accessible, skipping bypass tests for this protocol.")
            return

        if config.ONLY_BLOCKED_DOMAINS:
            domains_to_test = blocked
            ui.print_info(f"Domains to unblock: {ui.style(', '.join(blocked), bright=True)}")
        else:
            domains_to_test = cfg.domains

    strategies = strategy_manager.get_strategies_for_test(test_key)
    ui.print_info(f"\n- Starting tests with {len(strategies)} loaded strategies...")

    label = "Avg Time" if len(domains_to_test) > 1 or cfg.repeats > 1 else "Time"

    for i, strategy in enumerate(strategies, 1):
        print(f"\n{ui.style(f'[{i}/{len(strategies)}]', ui.Fore.BLUE, bright=True)} Testing: {strategy.name}")
        res = runtime.strategy_tester.test_strategy(domains_to_test, strategy, test_params, cfg.repeats, cfg.ipset_path)

        if res.success:
            status = ui.style(f"SUCCESS ({label}: {res.avg_time:.3f}s)", ui.Fore.GREEN, bright=True)
            print(f"  Result: {status}")
            entries.append(_ReportEntry(strategy.name, res.avg_time))
        else:
            err_color = ui.Fore.RED if res.is_winws_error else ui.Fore.YELLOW
            print(f"  Result: {ui.style('FAILED', ui.Fore.RED)} - {ui.style(res.error_msg, err_color)}")


def _format_report_text(title: str, sections: list[tuple[str, list[_ReportEntry]]], time_label: str) -> str:
    """Formats report sections as plain text for file output."""
    lines = [title, "=" * len(title), ""]
    for section_title, entries in sections:
        lines.append(f"# Successful {section_title} strategies (sorted by speed):")
        lines.extend(f"  ({time_label}: {entry.time:.3f}s) {entry.strategy}" for entry in entries)
        lines.append("")
    return "\n".join(lines)


def _print_and_save_report(
    results: dict[str, list[_ReportEntry]],
    cfg: _TestConfig,
    dns_stats: dict[str, int],
    save_path: Path,
) -> None:
    """Prints test summary to console and saves it to file."""
    if cfg.ipset_path is not None:
        title = f"SUMMARY for IPSet: {cfg.ipset_path.name}"
        empty_target = "ipset"
    else:
        title = f"SUMMARY for {', '.join(cfg.domains)}"
        empty_target = "domains" if len(cfg.domains) > 1 else "domain"

    ui.print_header(title)

    sections = [
        (spec["title"], sorted(entries, key=lambda r: r.time))
        for key, spec in engine.TEST_SPECS.items()
        if (entries := results.get(key))
    ]
    if not sections:
        ui.print_warn(f"No working strategies found for the given {empty_target}.")
        return

    time_label = "Avg Time" if len(cfg.domains) > 1 or cfg.repeats > 1 else "Time"

    print()
    for section_title, entries in sections:
        header = ui.style(f"Successful {section_title} strategies", ui.Fore.GREEN, bright=True)
        print(f"{header} (sorted by speed):")
        for entry in entries:
            print(f"  ({time_label}: {entry.time:.3f}s) {entry.strategy}")
        print()

    total = dns_stats["hits"] + dns_stats["misses"]
    if total > 0:
        hit_rate = dns_stats["hits"] / total * 100
        ui.print_info(
            f"DNS Cache Stats: {dns_stats['hits']} hits, {dns_stats['misses']} misses ({hit_rate:.1f}% hit rate)"
        )

    try:
        save_path.write_text(_format_report_text(title, sections, time_label), encoding="utf-8")
        ui.print_ok(f"\nSummary report saved to: {save_path}")
    except OSError as e:
        ui.print_err(f"Failed to save summary report: {e}")


def run_blockcheck(mode: TestMode = "domain") -> None:
    """Interactive entry point for DPI block checking."""
    ui.print_header("Running Block Checker")

    strategies_path = config.IP_STRATEGIES_PATH if mode == "ipset" else config.STRATEGIES_PATH
    try:
        engine.check_prerequisites([config.WINWS_PATH, config.CURL_PATH, strategies_path])
        cfg = _configure_test(mode)
    except engine.PrerequisiteError as e:
        ui.print_err(str(e))
        return
    except KeyboardInterrupt:
        ui.print_info("\nBlockChecker stopped by user.")
        return

    if not cfg:
        return

    ui.print_header("Loading strategies")
    kind = "IP" if mode == "ipset" else "domain"
    ui.print_info(f"Using {kind} strategies file: {strategies_path.name}")

    strategy_manager = engine.StrategyManager(strategies_path)
    for key in cfg.enabled_checks:
        count = len(strategy_manager.get_strategies_for_test(key))
        ui.print_info(f"Loaded {count} strategies for {engine.TEST_SPECS[key]['title']}.")

    results: dict[str, list[_ReportEntry]] = {}
    with engine.TestRuntime() as runtime:
        runtime.curl_runner.set_allowed_domains(cfg.domains)
        try:
            for key in cfg.enabled_checks:
                _run_test_suite(runtime, cfg, strategy_manager, key, results.setdefault(key, []))
        except KeyboardInterrupt:
            ui.print_warn("\nStopped by user. Showing results for completed tests...")

        dns_stats = runtime.dns_cache.get_stats()

    _print_and_save_report(results, cfg, dns_stats, config.BASE_DIR / "result.txt")
