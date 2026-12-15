import msvcrt
import shutil
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Self

_BOLD = "\033[1m"
_RESET = "\033[0m"
_ROW_BG = "\033[48;2;26;35;44m"

_EXT_KEYS = {"H": "UP", "P": "DOWN", "G": "HOME", "O": "END", "I": "PGUP", "Q": "PGDN"}
_KEY_MAP = {"\r": "ENTER", "\n": "ENTER", "\x1b": "ESC", " ": "SPACE", "й": "q", "н": "y", "т": "n", "ф": "a"}


class Fore:
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[38;2;242;204;96m"
    GRAY = "\033[90m"
    ACCENT = "\033[38;2;14;165;233m"
    RESET = "\033[39m"


@dataclass(slots=True)
class StatusBadge:
    text: str
    color: str
    detail: str = ""


@dataclass(slots=True)
class MenuItem[T]:
    value: T
    label: str
    description: str = ""
    muted: bool = False


@dataclass(slots=True)
class MenuSection[T]:
    title: str
    items: list[MenuItem[T]]


def style(text: str, color: str = "", *, bright: bool = False) -> str:
    """Wraps text in ANSI color/weight codes."""
    if not color and not bright:
        return text
    return f"{_BOLD if bright else ''}{color}{text}{_RESET}"


def _width(preferred: int | None = None) -> int:
    cols = shutil.get_terminal_size((80, 24)).columns
    return min(64 if preferred is None else preferred, max(20, cols - 4))


def _divider(width: int) -> str:
    return style("─" * width, Fore.GRAY)


def _truncate(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…" if max_len > 1 else "…"


def _print_status(icon: str, color: str, msg: str) -> None:
    text = msg.lstrip("\n")
    newlines = "\n" * (len(msg) - len(text))
    print(f"{newlines}  {style(icon, color)} {text}")


def print_info(msg: str) -> None:
    _print_status("›", Fore.ACCENT, msg)


def print_ok(msg: str) -> None:
    _print_status("✓", Fore.GREEN, msg)


def print_warn(msg: str) -> None:
    _print_status("!", Fore.YELLOW, msg)


def print_err(msg: str) -> None:
    _print_status("×", Fore.RED, msg)


def print_divider(width: int | None = None) -> None:
    print(f"  {_divider(_width(width))}")


def print_header(msg: str, width: int | None = None) -> None:
    print(f"\n  {style(msg, bright=True)}")
    print_divider(width)


def clear_screen() -> None:
    """Clears the visible terminal viewport while preserving scrollback history."""
    print("\033[2J\033[H", end="", flush=True)


def _flush_input() -> None:
    """Discards any buffered keypresses waiting in the console input queue."""
    while msvcrt.kbhit():
        if msvcrt.getwch() in ("\x00", "\xe0"):
            msvcrt.getwch()


def _read_key() -> str:
    """Reads a single keypress and normalizes navigation keys and RU layout."""
    ch = msvcrt.getwch()
    if ch == "\x03":
        raise KeyboardInterrupt
    if ch in ("\x00", "\xe0"):
        return _EXT_KEYS.get(msvcrt.getwch(), "")
    low = ch.lower()
    return _KEY_MAP.get(low, low)


def _move_index(key: str, index: int, count: int, page: int = 8) -> int | None:
    return {
        "UP": (index - 1) % count,
        "DOWN": (index + 1) % count,
        "HOME": 0,
        "END": count - 1,
        "PGUP": max(0, index - page),
        "PGDN": min(count - 1, index + page),
    }.get(key)


def _hotkey_index(key: str, count: int) -> int | None:
    if count <= 9 and len(key) == 1 and "1" <= key <= str(count):
        return int(key) - 1
    return None


class _FrameRenderer:
    """Redraws multi-line frames in-place without flicker and always restores cursor."""

    def __init__(self, *, clear_on_exit: bool = False) -> None:
        self._lines = 0
        self._clear_on_exit = clear_on_exit

    def __enter__(self) -> Self:
        print("\033[?25l", end="", flush=True)
        return self

    def __exit__(self, *_exc) -> None:
        tail = (f"{self._rewind()}\033[J" if self._clear_on_exit else "\n") if self._lines else ""
        print(f"{tail}\033[?25h", end="", flush=True)

    def _rewind(self) -> str:
        return f"\033[{self._lines - 1}A\r" if self._lines > 1 else ("\r" if self._lines else "")

    def render(self, lines: Sequence[str]) -> None:
        body = "\n".join(f"{line}\033[K" for line in lines)
        print(f"{self._rewind()}{body}\033[J", end="", flush=True)
        self._lines = len(lines)


def _render_row(
    text: str,
    width: int,
    *,
    selected: bool = False,
    muted: bool = False,
    hotkey: str | None = None,
    checked: bool | None = None,
) -> str:
    parts: list[str] = []
    prefix_w = 2
    if hotkey is not None:
        hk_col = Fore.GRAY if (muted and not selected) else Fore.ACCENT
        parts.append(f"{hk_col}{hotkey}  ")
        prefix_w += 3
    if checked is not None:
        dot = f"{Fore.GREEN}●" if checked else f"{Fore.GRAY}○"
        parts.append(f"{dot}  ")
        prefix_w += 3

    label = _truncate(text, width - prefix_w)
    prefix = "".join(parts)
    if selected:
        pad = " " * max(0, width - prefix_w - len(label))
        return f"  {_ROW_BG}  {prefix}{_BOLD}{Fore.RESET}{label}{pad}{_RESET}"

    lbl_col = Fore.GRAY if (muted or checked is False) else Fore.RESET
    return f"    {prefix}{lbl_col}{label}{_RESET}"


def _format_header(title: str, status: StatusBadge | None, width: int) -> str:
    if not status:
        return f"  {style(title, bright=True)}"

    max_w = max(10, width - len(title) - 2)
    if status.detail and (avail := max_w - len(status.text) - 3) >= 4:
        detail = _truncate(status.detail, avail)
        vis_len = len(status.text) + 3 + len(detail)
        rendered = f"{style(status.text, status.color)}{style(' · ', Fore.GRAY)}{detail}"
    else:
        text = _truncate(status.text, max_w)
        vis_len = len(text)
        rendered = style(text, status.color)

    gap = " " * max(2, width - len(title) - vis_len)
    return f"  {style(title, bright=True)}{gap}{rendered}"


def _frame(
    title: str,
    body: Sequence[str],
    controls: str,
    width: int,
    *,
    status: StatusBadge | None = None,
    above_controls: Sequence[str] = (),
    below_controls: Sequence[str] = (),
) -> list[str]:
    div = f"  {_divider(width)}"
    return [
        "",
        _format_header(title, status, width),
        div,
        *body,
        div,
        *above_controls,
        f"  {style(_truncate(controls, width), Fore.GRAY)}",
        *below_controls,
    ]


def _select_index(
    count: int,
    build_frame: Callable[[int], Sequence[str]],
    *,
    clear_on_exit: bool = True,
    allow_quit: bool = False,
) -> int | None:
    index = 0
    cancel_keys = ("ESC", "q") if allow_quit else ("ESC",)
    _flush_input()
    with _FrameRenderer(clear_on_exit=clear_on_exit) as renderer:
        while True:
            renderer.render(build_frame(index))
            key = _read_key()
            if (moved := _move_index(key, index, count)) is not None:
                index = moved
            elif key == "ENTER":
                return index
            elif key in cancel_keys:
                return None
            elif (hk := _hotkey_index(key, count)) is not None:
                return hk


def pause(message: str = "Press any key to return to menu...") -> None:
    """Waits for a single keypress."""
    print(f"\n  {_divider(_width())}")
    print(f"  {style(message, Fore.GRAY)}", end="", flush=True)
    _flush_input()
    with suppress(KeyboardInterrupt):
        _read_key()
    print()


def ask_input(prompt: str, default: str = "") -> str:
    """Styled single-line text input."""
    suffix = f" {style(f'(default: {default})', Fore.GRAY)}" if default else ""
    _flush_input()
    value = input(f"  {style('›', Fore.ACCENT)} {prompt}{suffix}: ").strip()
    return value or default


def ask_yes_no(question: str, default_yes: bool = True) -> bool:
    """Single-key yes/no prompt supporting EN and RU keyboard layouts."""
    options = "[Y/n]" if default_yes else "[y/N]"
    print(f"  {style('?', Fore.ACCENT)} {question} {style(options, Fore.GRAY)} ", end="", flush=True)
    _flush_input()

    while True:
        key = _read_key()
        if key in ("ENTER", "ESC", "y", "n"):
            answer = default_yes if key == "ENTER" else key == "y"
            break

    print(style("Yes", Fore.GREEN) if answer else style("No", Fore.GRAY))
    return answer


def run_menu[T](
    title: str,
    sections: Sequence[MenuSection[T]],
    status: StatusBadge | None = None,
) -> T | None:
    """Interactive grouped menu with instant 1–9 hotkeys and arrow navigation."""
    items = [item for sec in sections for item in sec.items]
    if not items:
        return None

    use_hk = len(items) <= 9

    def build_frame(index: int) -> list[str]:
        width = _width()
        body: list[str] = []
        flat_idx = 0
        for sec in sections:
            body.extend(["", f"  {style(sec.title, Fore.GRAY)}"])
            for item in sec.items:
                hk = str(flat_idx + 1) if use_hk else None
                body.append(_render_row(item.label, width, selected=flat_idx == index, muted=item.muted, hotkey=hk))
                flat_idx += 1
        body.append("")

        hk_hint = f"1–{len(items)} run · " if use_hk else ""
        controls = f"{hk_hint}↑↓ select · enter confirm · q quit"
        desc = _truncate(items[index].description, width)
        above = (f"  {desc}",) if desc else ()
        return _frame(title, body, controls, width, status=status, above_controls=above)

    idx = _select_index(len(items), build_frame, clear_on_exit=False, allow_quit=True)
    return items[idx].value if idx is not None else None


def ask_choice[T](
    prompt: str,
    choices: Sequence[T],
    label: Callable[[T], str] = str,
) -> T | None:
    """Interactive framed single-choice selector with scrolling and 1–9 hotkeys."""
    if not choices:
        return None

    title = prompt.rstrip(":")
    labels = [label(c) for c in choices]
    use_hk = len(choices) <= 9
    scroll = 0

    def build_frame(index: int) -> list[str]:
        nonlocal scroll
        width = _width()
        max_vis = min(12, max(4, shutil.get_terminal_size((80, 24)).lines - 8))
        scroll = max(min(scroll, index), index - max_vis + 1)
        end = min(len(choices), scroll + max_vis)

        body: list[str] = []
        if scroll > 0:
            body.append(f"  {style(f'↑ {scroll} more', Fore.GRAY)}")
        body.extend(
            _render_row(labels[i], width, selected=i == index, hotkey=str(i + 1) if use_hk else None)
            for i in range(scroll, end)
        )
        if (rem := len(choices) - end) > 0:
            body.append(f"  {style(f'↓ {rem} more', Fore.GRAY)}")

        hint = f"1–{len(choices)} run · " if use_hk else ""
        return _frame(title, body, f"{hint}↑↓ select · enter confirm · esc cancel", width)

    selected = _select_index(len(choices), build_frame)
    if selected is None:
        print(f"  {style(f'– {title}: cancelled', Fore.GRAY)}")
        return None

    print_ok(f"{title}: {style(labels[selected], bright=True)}")
    return choices[selected]


def ask_multi_choice[T](
    prompt: str,
    choices: Sequence[T],
    defaults: Sequence[bool] | None = None,
    label: Callable[[T], str] = str,
    *,
    require_non_empty: bool = False,
) -> list[T] | None:
    """Interactive framed multi-select toggle list with ●/○ indicators and 1–9 instant toggle."""
    if not choices:
        return []

    title = prompt.rstrip(":")
    labels = [label(c) for c in choices]
    checked = list(defaults) if defaults is not None else [False] * len(choices)
    use_hk = len(choices) <= 9
    index = 0
    warn_empty = False

    def build_frame() -> list[str]:
        width = _width()
        body = [
            _render_row(lbl, width, selected=i == index, hotkey=str(i + 1) if use_hk else None, checked=checked[i])
            for i, lbl in enumerate(labels)
        ]
        toggle_hint = f"1–{len(choices)} / space toggle" if use_hk else "space toggle"
        below = (f"  {style('!', Fore.YELLOW)} Select at least one option",) if warn_empty else ()
        return _frame(title, body, f"{toggle_hint} · a all · enter confirm · esc cancel", width, below_controls=below)

    _flush_input()
    with _FrameRenderer(clear_on_exit=True) as renderer:
        while True:
            renderer.render(build_frame())
            key = _read_key()
            if (moved := _move_index(key, index, len(choices))) is not None:
                index = moved
            elif key == "SPACE":
                checked[index] = not checked[index]
                warn_empty = False
            elif key == "a":
                checked = [not all(checked)] * len(choices)
                warn_empty = False
            elif (hk := _hotkey_index(key, len(choices))) is not None:
                checked[hk] = not checked[hk]
                warn_empty = False
            elif key == "ENTER":
                if require_non_empty and not any(checked):
                    warn_empty = True
                    continue
                confirmed = True
                break
            elif key == "ESC":
                confirmed = False
                break

    if not confirmed:
        print(f"  {style(f'– {title}: cancelled', Fore.GRAY)}")
        return None

    selected = [c for c, on in zip(choices, checked) if on]
    summary = ", ".join(lbl for lbl, on in zip(labels, checked) if on) or "none"
    print_ok(f"{title}: {style(summary, bright=True)}")
    return selected
