import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import config

_COMMENT_RE = re.compile(r"^(@?rem(\s|$)|::)", re.IGNORECASE)
_SET_RE = re.compile(r"^@?set\s+(.+)$", re.IGNORECASE)
_SET_FLAG_RE = re.compile(r"^/[ap](?:\s|$)", re.IGNORECASE)
_NON_LAUNCH_RE = re.compile(r"^@?(?:set|taskkill|if|echo|find|findstr)(?:\s|$)", re.IGNORECASE)
_TOKEN_RE = re.compile(r'(?:[^\s"]|"[^"]*")+')

_NON_STRATEGY_PREFIXES = ("--filter-", "--wf-", "--hostlist", "--ipset")


@dataclass(slots=True)
class PresetRule:
    """A single --new block with expanded args and raw tokens split for lossless patching."""

    filter_args: list[str]
    strategy_args: list[str]
    leading_raw: list[str]
    strategy_raw: list[str]
    trailing_raw: list[str]


@dataclass(slots=True)
class ParsedPreset:
    """Parsed .bat/.cmd preset with resolved command args and patchable raw structure."""

    executable_path: Path
    args: list[str]
    rules: list[PresetRule]
    before_rules: list[str]
    after_rules: list[str]


def list_presets(directory: Path = config.BASE_DIR) -> list[Path]:
    """Returns sorted preset paths (.bat/.cmd, excluding tool*)."""
    try:
        return sorted(
            f
            for f in directory.iterdir()
            if f.is_file() and f.suffix.lower() in (".bat", ".cmd") and not f.stem.lower().startswith("tool")
        )
    except OSError:
        return []


def _find_command_span(lines: Sequence[str]) -> tuple[int, int, list[str]] | None:
    """Finds (start_line, end_line, raw_lines_without_caret) for the winws.exe command."""
    raw_lines: list[str] = []
    start: int | None = None

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if start is None:
            if not stripped or _COMMENT_RE.match(stripped):
                continue
            if _NON_LAUNCH_RE.match(stripped) or "winws.exe" not in stripped.lower():
                continue
            start = idx

        if stripped.endswith("^"):
            raw_lines.append(stripped[:-1].rstrip())
        else:
            raw_lines.append(stripped)
            return start, idx, raw_lines

    return (start, len(lines) - 1, raw_lines) if start is not None else None


def _extract_variables(lines: Sequence[str], dp0: str) -> dict[str, str]:
    """Extracts variables from 'set VAR=VALUE' and 'set \"VAR=VALUE\"' lines."""
    variables: dict[str, str] = {}
    for line in lines:
        m = _SET_RE.match(line.strip())
        if not m:
            continue
        assignment = m.group(1).strip()
        if _SET_FLAG_RE.match(assignment) or "=" not in assignment:
            continue
        if len(assignment) >= 2 and assignment[0] == '"' and assignment[-1] == '"':
            assignment = assignment[1:-1]
        name, value = assignment.split("=", 1)
        if name := name.strip().upper():
            variables[name] = re.sub(r"%~dp0", lambda _: dp0, value, flags=re.IGNORECASE)
    return variables


def _expand_tokens(raw_token: str, variables: Mapping[str, str], dp0: str) -> list[str]:
    """Expands %~dp0 and %VAR% placeholders in a raw token into unquoted argv token(s)."""
    text = re.sub(r"%~dp0", lambda _: dp0, raw_token, flags=re.IGNORECASE)
    for _ in range(10):
        updated = re.sub(
            r"%(\w+)%",
            lambda m: variables.get(m.group(1).upper(), m.group(0)),
            text,
            flags=re.IGNORECASE,
        )
        if updated == text:
            break
        text = updated
    return [u for t in _TOKEN_RE.findall(text) if (u := t.replace('"', ""))]


def _parse_rules(items: Sequence[tuple[int, str, list[str]]]) -> list[PresetRule]:
    """Splits post-header tokens on --new and classifies filter vs strategy tokens."""
    groups: list[list[tuple[str, list[str]]]] = [[]]
    for _, raw_tok, exp in items:
        if exp == ["--new"]:
            groups.append([])
        else:
            groups[-1].append((raw_tok, exp))

    rules: list[PresetRule] = []
    for group in groups:
        if not group:
            continue
        filter_args: list[str] = []
        strategy_args: list[str] = []
        leading_raw: list[str] = []
        strategy_raw: list[str] = []
        trailing_raw: list[str] = []

        for raw_tok, exp in group:
            is_non_strat = bool(exp) and all(t.startswith(_NON_STRATEGY_PREFIXES) for t in exp)
            if is_non_strat:
                (trailing_raw if strategy_raw else leading_raw).append(raw_tok)
            else:
                strategy_raw.append(raw_tok)
            for tok in exp:
                (filter_args if tok.startswith(_NON_STRATEGY_PREFIXES) else strategy_args).append(tok)

        rules.append(PresetRule(filter_args, strategy_args, leading_raw, strategy_raw, trailing_raw))

    return rules


def parse_preset(preset_path: Path) -> ParsedPreset:
    """Parses a .bat/.cmd preset into resolved args and patchable --new rules."""
    lines = preset_path.read_text(encoding="utf-8-sig").splitlines()

    span = _find_command_span(lines)
    if not span:
        raise ValueError(f"Could not find winws.exe command in {preset_path.name}")

    start_line, end_line, raw_cmd_lines = span
    dp0 = str(preset_path.resolve().parent).rstrip("\\") + "\\"
    variables = _extract_variables(lines[:start_line], dp0)

    flat = [
        (line_idx, raw_tok, _expand_tokens(raw_tok, variables, dp0))
        for line_idx, line in enumerate(raw_cmd_lines)
        for raw_tok in _TOKEN_RE.findall(line)
    ]

    winws_idx = next(
        (i for i, (_, _, exp) in enumerate(flat) if exp and PureWindowsPath(exp[0]).name.lower() == "winws.exe"),
        None,
    )
    if winws_idx is None:
        raise ValueError(f"Could not extract winws.exe from {preset_path.name}")

    executable_path = Path(flat[winws_idx][2][0])
    args = [tok for _, _, exp in flat[winws_idx + 1 :] for tok in exp]

    post_winws = range(winws_idx + 1, len(flat))
    rule_start = next((i for i in post_winws if any(t.startswith("--filter-") for t in flat[i][2])), None)
    if rule_start is None:
        rule_start = next((i for i in post_winws if any(t.startswith("--wf-") for t in flat[i][2])), None)

    header_by_line: dict[int, list[str]] = {}
    for line_idx, raw_tok, _ in flat if rule_start is None else flat[:rule_start]:
        header_by_line.setdefault(line_idx, []).append(raw_tok)
    raw_header_lines = [" ".join(toks) for _, toks in sorted(header_by_line.items())]

    return ParsedPreset(
        executable_path=executable_path,
        args=args,
        rules=[] if rule_start is None else _parse_rules(flat[rule_start:]),
        before_rules=[*lines[:start_line], *(f"{line} ^" for line in raw_header_lines)],
        after_rules=lines[end_line + 1 :],
    )


def save_patched_preset(
    parsed: ParsedPreset,
    replacements: Mapping[int, Sequence[str]],
    source_path: Path,
) -> Path:
    """Writes patched preset to <stem>_optimized.cmd (UTF-8) and returns the output path."""
    last = len(parsed.rules) - 1
    rule_lines = [
        " ".join([*r.leading_raw, *(replacements.get(i) or r.strategy_raw), *r.trailing_raw])
        + (" --new ^" if i < last else "")
        for i, r in enumerate(parsed.rules)
    ]
    out = source_path.with_name(f"{source_path.stem}_optimized.cmd")
    out.write_text("\n".join([*parsed.before_rules, *rule_lines, *parsed.after_rules]) + "\n", encoding="utf-8")
    return out
