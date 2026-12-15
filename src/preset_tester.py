from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

import config

from . import engine, ui
from .preset_parser import list_presets, parse_preset

_GENERAL_HOSTLIST_NAME = "list-general.txt"
_SUMMARY_COLS: tuple[tuple[str, str], ...] = (
    ("http", "HTTP"),
    ("https_tls13", "HTTPS"),
    ("http3", "HTTP/3"),
)


@dataclass(slots=True)
class _PresetResult:
    """Aggregated test result for a single preset."""

    name: str
    scores: dict[str, tuple[int, int]] = field(default_factory=dict)
    avg_time: float | None = None
    error: str = ""

    @property
    def total_passed(self) -> int:
        return sum(passed for passed, _ in self.scores.values())

    @property
    def total_count(self) -> int:
        return sum(total for _, total in self.scores.values())


def _prepare_args(args: Sequence[str], general_flag: str) -> list[str]:
    """Replaces --hostlist=...list-general.txt tokens with --hostlist-domains=..."""
    if not general_flag:
        return list(args)
    return [
        general_flag
        if tok.startswith("--hostlist=")
        and PureWindowsPath(tok.removeprefix("--hostlist=")).name.lower() == _GENERAL_HOSTLIST_NAME
        else tok
        for tok in args
    ]


def _test_single_preset(
    runtime: engine.TestRuntime,
    preset_path: Path,
    protocols: Sequence[tuple[str, list[str]]],
    general_flag: str,
    domain_w: int,
) -> _PresetResult:
    """Runs a single preset across all protocols and logs per-domain results."""
    scores: dict[str, tuple[int, int]] = {}
    passed_time = 0.0

    try:
        args = _prepare_args(parse_preset(preset_path).args, general_flag)
        with runtime.winws_manager.run(args):
            for proto_idx, (test_key, domains) in enumerate(protocols):
                lead = "\n" if proto_idx else ""
                print(f"{lead}  {ui.style(engine.TEST_SPECS[test_key]['title'], bright=True)}")

                passed = 0
                for res in runtime.test_domains(domains, test_key):
                    if res.success:
                        passed += 1
                        passed_time += res.time_taken
                        icon, detail = ui.style("✓", ui.Fore.GREEN), f"{res.time_taken:.3f}s"
                    else:
                        icon, detail = ui.style("×", ui.Fore.RED), ui.style(res.short_error, ui.Fore.YELLOW)
                    print(f"    {icon}  {res.domain:<{domain_w}}  {detail}")

                scores[test_key] = (passed, len(domains))
    except (OSError, ValueError, engine.WinwsError) as e:
        error = " ".join(str(e).split()) or "Unknown error"
        ui.print_err(ui.style(error, ui.Fore.RED))
        return _PresetResult(preset_path.stem, error=error)

    res = _PresetResult(preset_path.stem, scores)
    if res.total_passed:
        res.avg_time = passed_time / res.total_passed
    avg_part = f" {ui.style('·', ui.Fore.GRAY)} {res.avg_time:.3f}s avg" if res.avg_time is not None else ""
    ui.print_info(f"\n{res.total_passed}/{res.total_count} passed{avg_part}")
    return res


def _style_score(passed: int, total: int, width: int) -> str:
    """Formats and colors a passed/total counter with alignment applied before ANSI codes."""
    if total == 0:
        return ui.style("─".rjust(width), ui.Fore.GRAY)
    color = ui.Fore.GREEN if passed == total else ui.Fore.RED if passed == 0 else ui.Fore.YELLOW
    return ui.style(f"{passed}/{total}".rjust(width), color)


def _print_summary(results: Sequence[_PresetResult]) -> None:
    """Prints a ranked summary table of tested presets."""
    ranked = sorted(
        results,
        key=lambda r: (bool(r.error), -r.total_passed, r.avg_time if r.avg_time is not None else float("inf")),
    )
    ok = [r for r in ranked if not r.error]
    rank_w = max(1, len(str(len(ok))))
    preset_w = max(len("Preset"), *(len(r.name) for r in ranked))
    proto_w = {
        key: max(len(title), *(len(f"{r.scores[key][1]}/{r.scores[key][1]}") for r in ok[:1] if key in r.scores), 0)
        for key, title in _SUMMARY_COLS
    }
    total_w = max(len("Total"), *(len(f"{r.total_count}/{r.total_count}") for r in ok[:1]), 0)
    avg_w = max(len("Avg"), *(len(f"{r.avg_time:.3f}s") for r in ok if r.avg_time is not None), 0)

    header = "  ".join(
        [
            "#".rjust(rank_w),
            "Preset".ljust(preset_w),
            *(title.rjust(proto_w[key]) for key, title in _SUMMARY_COLS),
            "Total".rjust(total_w),
            "Avg".rjust(avg_w),
        ]
    )
    table_w = max(64, len(header))

    ui.print_header(f"Summary · Test Presets ({len(ranked)} tested)", width=table_w)
    print(f"  {ui.style(header, ui.Fore.GRAY)}")
    ui.print_divider(table_w)

    for rank, res in enumerate(ranked, 1):
        name_col = res.name.ljust(preset_w)
        if res.error:
            rank_col = ui.style("─".rjust(rank_w), ui.Fore.GRAY)
            print(f"  {rank_col}  {name_col}  {ui.style(f'× {res.error}', ui.Fore.RED)}")
            continue

        cols = [
            ui.style(str(rank).rjust(rank_w), ui.Fore.GRAY),
            name_col,
            *(_style_score(*res.scores.get(key, (0, 0)), proto_w[key]) for key, _ in _SUMMARY_COLS),
            _style_score(res.total_passed, res.total_count, total_w),
            f"{res.avg_time:.3f}s".rjust(avg_w)
            if res.avg_time is not None
            else ui.style("─".rjust(avg_w), ui.Fore.GRAY),
        ]
        print(f"  {'  '.join(cols)}")


def test_presets() -> None:
    """Runs all presets sequentially across HTTP, HTTPS (TLS 1.3), and HTTP/3."""
    presets = list_presets()
    if not presets:
        ui.print_header("Test Presets")
        ui.print_err(f"No configuration files (.bat, .cmd) found in {config.BASE_DIR}")
        return

    if not engine.check_prerequisites(config.DOMAIN_PRESETS_PATH):
        return

    domain_presets = engine.DomainPresetParser(config.DOMAIN_PRESETS_PATH)
    test_domains = domain_presets.get_preset_test_domains()
    protocols = [(key, domains) for key, _ in _SUMMARY_COLS if (domains := test_domains.get(key))]
    if not protocols:
        ui.print_err("No test domains configured.")
        return

    general_hosts = domain_presets.get_general_hostlist_domains()
    general_flag = f"--hostlist-domains={','.join(general_hosts)}" if general_hosts else ""
    domain_w = max(len(d) for _, domains in protocols for d in domains)

    results: list[_PresetResult] = []
    total = len(presets)

    with engine.TestRuntime() as runtime:
        try:
            for idx, preset_path in enumerate(presets, 1):
                ui.print_header(f"{idx}/{total} · {preset_path.stem}")
                results.append(_test_single_preset(runtime, preset_path, protocols, general_flag, domain_w))
        except KeyboardInterrupt:
            suffix = " Showing results for completed presets..." if results else ""
            ui.print_warn(f"\nStopped by user.{suffix}")

    if results:
        _print_summary(results)
