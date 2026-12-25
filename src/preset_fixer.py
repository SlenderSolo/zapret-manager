import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import config

from . import engine, ui
from .preset_parser import ParsedPreset, PresetRule, list_presets, parse_preset, save_fixed_preset

_EXCLUDE_PREFIXES = ("--hostlist-exclude", "--ipset-exclude")


@dataclass(slots=True)
class _RuleTarget:
    test_type: str
    desync_key: str
    domains: list[str]
    ipset_path: Path | None
    label: str


def _classify_test_type(filter_args: Sequence[str]) -> str | None:
    """Determines protocol test_type from a rule's expanded filter/--wf tokens."""
    prefix = "--filter-" if any(t.startswith("--filter-") for t in filter_args) else "--wf-"
    detected: set[str] = set()

    for tok in filter_args:
        if not tok.startswith(prefix):
            continue
        key, sep, val = tok.removeprefix(prefix).partition("=")
        if not sep:
            continue
        values = {v.strip().lower() for v in val.split(",")}
        match key:
            case "tcp" if "443" in values:
                detected.add("https_tls13")
            case "tcp" if "80" in values:
                detected.add("http")
            case "udp" if "443" in values:
                detected.add("http3")
            case "l7" if prefix == "--filter-" and "quic" in values:
                detected.add("http3")

    return next((k for k in ("https_tls13", "http", "http3") if k in detected), None)


def _desync_key(args: Sequence[str]) -> str:
    """Returns the --dpi-desync value from strategy tokens, or an empty string."""
    return next((t.split("=", 1)[1].strip() for t in args if t.startswith("--dpi-desync=")), "")


def _resolve_target(
    rule: PresetRule,
    script_dir: Path,
    domain_presets: engine.DomainPresetParser,
) -> _RuleTarget | None:
    """Resolves testing target for a rule, or returns None if untestable."""
    test_type = _classify_test_type(rule.filter_args)
    if not test_type:
        return None

    desync_key = _desync_key(rule.strategy_args)
    if not desync_key:
        return None

    raw_ipset = next((t.split("=", 1)[1].strip() for t in rule.filter_args if t.startswith("--ipset=")), "")
    ipset_path: Path | None = None
    if raw_ipset:
        ipset_path = script_dir / raw_ipset
        if not ipset_path.exists():
            return None

    is_youtube = not ipset_path and any(
        "youtube" in t.lower() for t in rule.filter_args if not t.startswith(_EXCLUDE_PREFIXES)
    )
    resolved = domain_presets.resolve_rule_target(test_type, is_youtube=is_youtube, is_ipset=bool(ipset_path))
    if not resolved:
        return None

    domains, target_name = resolved
    title = engine.TEST_SPECS[test_type]["title"]
    label = f"{title} · {ipset_path.name if ipset_path else target_name}"
    return _RuleTarget(test_type, desync_key, domains, ipset_path, label)


def _group_candidates(
    target: _RuleTarget,
    bank: engine.StrategyManager,
    original: engine.Strategy,
) -> list[tuple[str, list[engine.Strategy]]]:
    """Groups unique candidates by desync type: the original type first, the others in random order."""
    seen = {tuple(sorted(original.build_command(target.domains, target.ipset_path)))}
    groups: dict[str, list[engine.Strategy]] = {}

    for candidate in bank.get_strategies_for_test(target.test_type):
        if not (key := _desync_key(candidate.params)):
            continue
        cmd_key = tuple(sorted(candidate.build_command(target.domains, target.ipset_path)))
        if cmd_key not in seen:
            seen.add(cmd_key)
            groups.setdefault(key, []).append(candidate)

    order = [key for key in groups if key != target.desync_key]
    random.shuffle(order)
    if target.desync_key in groups:
        order.insert(0, target.desync_key)
    return [(key, groups[key]) for key in order]


def _find_replacement(
    runtime: engine.TestRuntime,
    target: _RuleTarget,
    bank: engine.StrategyManager,
    original: engine.Strategy,
    repeats: int,
) -> list[str] | None:
    """Tests one desync type at a time and returns the fastest params of the first type that works."""
    groups = _group_candidates(target, bank, original)
    if not groups:
        ui.print_warn("\nNo replacement candidates — keeping original.")
        return None

    use_avg = len(target.domains) > 1 or repeats > 1
    for group_num, (desync_key, candidates) in enumerate(groups, 1):
        noun = "candidate" if len(candidates) == 1 else "candidates"
        ui.print_info(
            f"\nTesting {len(candidates)} replacement {noun} "
            f"(desync: {desync_key}) · type {group_num}/{len(groups)}..."
        )

        working = [
            (candidate, res.avg_time)
            for candidate, res in engine.run_strategy_batch(
                runtime, candidates, target.domains, target.test_type, repeats, target.ipset_path
            )
            if res.success
        ]
        if working:
            best, best_time = min(working, key=lambda item: item[1])
            avg_suffix = ui.style(" avg", ui.Fore.GRAY) if use_avg else ""
            ui.print_ok(f"\nFixed ({best_time:.3f}s{avg_suffix}): {best.name}")
            return best.params

    ui.print_err("\nNo working replacement found — keeping original.")
    return None


def _print_summary(
    preset_path: Path,
    parsed: ParsedPreset,
    replacements: dict[int, list[str]],
    working: int,
    failed: int,
    skipped: int,
) -> None:
    """Prints fix summary and writes the fixed preset if needed."""
    ui.print_header(f"Summary · {preset_path.stem}")

    fixed = len(replacements)
    stats = [
        ui.style(f"{working} working", ui.Fore.GREEN if working else ui.Fore.GRAY),
        ui.style(f"{fixed} fixed", ui.Fore.ACCENT if fixed else ui.Fore.GRAY),
        ui.style(f"{failed} failed", ui.Fore.RED if failed else ui.Fore.GRAY),
        ui.style(f"{skipped} skipped", ui.Fore.GRAY),
    ]
    ui.print_info(ui.style(" · ", ui.Fore.GRAY).join(stats))

    if replacements:
        try:
            saved_path = save_fixed_preset(parsed, replacements, preset_path)
            ui.print_ok(f"Fixed preset saved to: {saved_path}")
        except OSError as e:
            ui.print_err(f"Failed to save fixed preset: {e}")
    elif working == 0 and failed == 0:
        ui.print_warn("No testable rules found. No file written.")
    elif failed == 0:
        ui.print_ok("All testable rules are already working. No file written.")
    else:
        ui.print_warn("No rules could be fixed. No file written.")


def fix_preset(repeats: int = 1) -> None:
    """Interactively tests a preset and fixes broken rules."""
    presets = list_presets()
    if not presets:
        ui.print_header("Fix Preset")
        ui.print_err(f"No configuration files (.bat, .cmd) found in {config.BASE_DIR}")
        return

    if not engine.check_prerequisites(config.STRATEGIES_PATH, config.IP_STRATEGIES_PATH, config.DOMAIN_PRESETS_PATH):
        return

    ui.print_header("Fix Preset")
    preset_path = ui.ask_choice("Select preset to fix", presets, label=lambda p: p.stem)
    if not preset_path:
        return

    try:
        parsed = parse_preset(preset_path)
    except (OSError, ValueError) as e:
        ui.print_err(str(e))
        return

    domain_presets = engine.DomainPresetParser(config.DOMAIN_PRESETS_PATH)
    script_dir = preset_path.resolve().parent
    testable = [
        (idx, rule, target)
        for idx, rule in enumerate(parsed.rules)
        if (target := _resolve_target(rule, script_dir, domain_presets))
    ]
    skipped = len(parsed.rules) - len(testable)

    if not testable:
        _print_summary(preset_path, parsed, {}, 0, 0, skipped)
        return

    domain_strategies = engine.StrategyManager(config.STRATEGIES_PATH)
    ip_strategies = engine.StrategyManager(config.IP_STRATEGIES_PATH)
    replacements: dict[int, list[str]] = {}
    working = failed = 0
    total = len(testable)

    try:
        with engine.TestRuntime() as runtime:
            for rule_num, (idx, rule, target) in enumerate(testable, 1):
                ui.print_header(f"Rule {rule_num}/{total} · {target.label}")
                runtime.curl_runner.set_allowed_domains(target.domains)

                original = engine.Strategy(engine.StrategyManager.TEST_KEY_MAP[target.test_type], rule.strategy_args)
                test_params = engine.TEST_SPECS[target.test_type]["test_params"]
                use_avg = len(target.domains) > 1 or repeats > 1

                indent = engine.print_test_item("Original", " ".join(rule.strategy_raw) or original.name)
                res = runtime.strategy_tester.test_strategy(
                    target.domains, original, test_params, repeats, target.ipset_path
                )
                engine.print_test_result(indent, res, use_avg=use_avg, note="keeping as-is")

                if res.success:
                    working += 1
                    continue

                bank = ip_strategies if target.ipset_path else domain_strategies
                if replacement := _find_replacement(runtime, target, bank, original, repeats):
                    replacements[idx] = replacement
                else:
                    failed += 1
    except KeyboardInterrupt:
        ui.print_warn("\nCancelled by user. No file was written.")
        return

    _print_summary(preset_path, parsed, replacements, working, failed, skipped)
