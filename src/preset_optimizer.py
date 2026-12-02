from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import config

from . import engine, ui
from .preset_parser import PresetRule, list_presets, parse_preset, save_patched_preset

_EXCLUDE_PREFIXES = ("--hostlist-exclude", "--ipset-exclude")
_DOMAIN_PRESET_MAP = {
    ("https_tls13", True): "Youtube",
    ("https_tls13", False): "Discord",
    ("http3", True): "Youtube QUIC",
}


@dataclass
class _RuleTarget:
    test_type: str
    desync_key: str
    domains: list[str]
    bank: engine.StrategyManager
    ipset_path: Path | None
    label: str


def _classify_test_type(filter_args: Sequence[str]) -> str | None:
    """Determines protocol test_type from a rule's expanded filter/--wf tokens."""
    prefix = "--filter-" if any(t.startswith("--filter-") for t in filter_args) else "--wf-"
    detected = set()

    for tok in filter_args:
        if tok.startswith(f"{prefix}tcp="):
            ports = {p.strip() for p in tok.split("=", 1)[1].split(",")}
            if "443" in ports:
                detected.add("https_tls13")
            elif "80" in ports:
                detected.add("http")
        elif tok.startswith(f"{prefix}udp="):
            if "443" in {p.strip() for p in tok.split("=", 1)[1].split(",")}:
                detected.add("http3")
        elif prefix == "--filter-" and tok.startswith("--filter-l7="):
            if "quic" in {p.strip().lower() for p in tok.split("=", 1)[1].split(",")}:
                detected.add("http3")

    return next((k for k in ("https_tls13", "http", "http3") if k in detected), None)


def _resolve_target(
    rule: PresetRule,
    script_dir: Path,
    domain_presets: engine.DomainPresetParser,
    domain_strategies: engine.StrategyManager,
    ip_strategies: engine.StrategyManager,
) -> tuple[_RuleTarget | None, str]:
    """Resolves testing target for a rule, or returns (None, skip_reason)."""
    test_type = _classify_test_type(rule.filter_args)
    if not test_type:
        return None, "untestable filter/protocol"

    desync_key = next((t.split("=", 1)[1].strip() for t in rule.strategy_args if t.startswith("--dpi-desync=")), "")
    if not desync_key:
        return None, "no --dpi-desync method"

    title = engine.TEST_SPECS[test_type]["title"]
    raw_ipset = next((t.split("=", 1)[1].strip() for t in rule.filter_args if t.startswith("--ipset=")), "")

    if raw_ipset:
        ipset_path = script_dir / raw_ipset
        if not ipset_path.exists():
            return None, f"ipset file not found: {ipset_path}"
        mode, preset_name = "ipset", "Base"
        bank, label = ip_strategies, f"{title} / IPSet ({ipset_path.name})"
    else:
        ipset_path = None
        bank = domain_strategies
        is_youtube = any("youtube" in t.lower() for t in rule.filter_args if not t.startswith(_EXCLUDE_PREFIXES))
        mode = "domain"
        preset_name = _DOMAIN_PRESET_MAP.get((test_type, is_youtube))
        label = f"{title} / {preset_name or config.DEFAULT_DOMAIN}"

    if preset_name:
        preset = domain_presets.get_preset_by_name(mode, preset_name)
        if not preset or not preset.domains:
            return None, f"{mode} preset '{preset_name}' not found or empty"
        domains = preset.domains
    else:
        domains = [config.DEFAULT_DOMAIN]

    return _RuleTarget(test_type, desync_key, domains, bank, ipset_path, label), ""


def _test_strategy(
    runtime: engine.TestRuntime,
    target: _RuleTarget,
    strategy: engine.Strategy,
    repeats: int,
) -> tuple[bool, float, str]:
    """Runs a single strategy test, turning WinwsError into a failed result."""
    test_params = engine.TEST_SPECS[target.test_type]["test_params"]
    try:
        res = runtime.strategy_tester.test_strategy(target.domains, strategy, test_params, repeats, target.ipset_path)
    except engine.WinwsError as e:
        return False, -1.0, str(e).strip()
    return res.success, res.avg_time, res.error_msg.strip()


def _find_replacement(
    runtime: engine.TestRuntime,
    target: _RuleTarget,
    original: engine.Strategy,
    repeats: int,
) -> list[str] | None:
    """Tests all matching candidates (excluding original) and returns the fastest working params."""
    expected_flag = f"--dpi-desync={target.desync_key}"
    seen = {tuple(sorted(original.build_command(target.domains, target.ipset_path)))}
    candidates: list[engine.Strategy] = []

    for candidate in target.bank.get_strategies_for_test(target.test_type):
        if expected_flag not in candidate.params:
            continue
        cmd_key = tuple(sorted(candidate.build_command(target.domains, target.ipset_path)))
        if cmd_key not in seen:
            seen.add(cmd_key)
            candidates.append(candidate)

    if not candidates:
        ui.print_warn("  No matching replacement candidates available.")
        return None

    ui.print_info(f"  Testing {len(candidates)} replacement candidate(s)...")
    best: engine.Strategy | None = None
    best_time = float("inf")

    for i, candidate in enumerate(candidates, 1):
        ok, avg_time, err = _test_strategy(runtime, target, candidate, repeats)
        if ok:
            ui.print_ok(f"  [{i}/{len(candidates)}] OK ({avg_time:.3f}s): {candidate.name}")
            if avg_time < best_time:
                best, best_time = candidate, avg_time
        else:
            print(f"  [{i}/{len(candidates)}] FAILED ({err}): {candidate.name}")

    if not best:
        return None

    ui.print_ok(f"  Selected fastest ({best_time:.3f}s): {best.name}")
    return best.params


def optimize_preset(repeats: int = 1) -> None:
    """Interactive entry point for repairing broken rules in a preset."""
    ui.print_header("Optimize Preset")

    presets = list_presets(config.BASE_DIR)
    if not presets:
        ui.print_err(f"No configuration files (.bat, .cmd) found in {config.BASE_DIR}")
        return

    selected = ui.ask_choice("Select a preset to optimize:", [p.stem for p in presets])
    if not selected:
        ui.print_info("Optimization cancelled.")
        return

    preset_path = next(p for p in presets if p.stem == selected)

    try:
        parsed = parse_preset(preset_path)
    except (OSError, ValueError) as e:
        ui.print_err(str(e))
        return

    try:
        engine.check_prerequisites(
            [
                config.WINWS_PATH,
                config.CURL_PATH,
                config.STRATEGIES_PATH,
                config.IP_STRATEGIES_PATH,
                config.DOMAIN_PRESETS_PATH,
            ]
        )
    except engine.PrerequisiteError as e:
        ui.print_err(str(e))
        return

    domain_strategies = engine.StrategyManager(config.STRATEGIES_PATH)
    domain_strategies.load_strategies()
    ip_strategies = engine.StrategyManager(config.IP_STRATEGIES_PATH)
    ip_strategies.load_strategies()
    domain_presets = engine.DomainPresetParser(config.DOMAIN_PRESETS_PATH)

    script_dir = preset_path.resolve().parent
    replacements: dict[int, list[str]] = {}
    working = failed = skipped = 0
    total = len(parsed.rules)

    try:
        with engine.TestRuntime() as runtime:
            for idx, rule in enumerate(parsed.rules):
                target, skip_reason = _resolve_target(rule, script_dir, domain_presets, domain_strategies, ip_strategies)
                if not target:
                    ui.print_info(f"\n[Rule {idx + 1}/{total}] Skipped ({skip_reason})")
                    skipped += 1
                    continue

                ui.print_info(f"\n[Rule {idx + 1}/{total}] {target.label} (desync: {target.desync_key})")
                runtime.curl_runner.set_allowed_domains(target.domains)
                original = engine.Strategy(engine.StrategyManager.TEST_KEY_MAP[target.test_type], rule.strategy_args)

                ok, avg_time, err = _test_strategy(runtime, target, original, repeats)
                if ok:
                    ui.print_ok(f"  Original strategy works ({avg_time:.3f}s) - keeping as-is.")
                    working += 1
                    continue

                ui.print_warn(f"  Original strategy failed: {err}")
                replacement = _find_replacement(runtime, target, original, repeats)
                if replacement:
                    replacements[idx] = replacement
                else:
                    ui.print_err("  No working replacement found - keeping original rule.")
                    failed += 1
    except KeyboardInterrupt:
        ui.print_warn("\nOptimization cancelled by user. No file was written.")
        return

    ui.print_header("Optimization Summary")
    print(f"Working: {working} | Replaced: {len(replacements)} | Failed: {failed} | Skipped: {skipped}")

    if replacements:
        saved_path = save_patched_preset(parsed, replacements, preset_path)
        ui.print_ok(f"Optimized preset saved to: {saved_path}")
    elif failed == 0:
        ui.print_ok("All testable rules are already working. No file written.")
    else:
        ui.print_warn("No rules could be repaired. No file written.")
