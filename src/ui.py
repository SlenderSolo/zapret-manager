from collections.abc import Callable, Sequence


class Fore:
    BLACK = "\033[30m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"
    RESET = "\033[39m"


class Style:
    BRIGHT = "\033[1m"
    NORMAL = "\033[22m"
    RESET_ALL = "\033[0m"


def style(text: str, color: str = "", *, bright: bool = False) -> str:
    """Wraps text in ANSI color/brightness codes."""
    if not color and not bright:
        return text
    if not color:
        return f"{Style.BRIGHT}{text}{Style.NORMAL}"
    prefix = f"{Style.BRIGHT if bright else ''}{color}"
    return f"{prefix}{text}{Style.RESET_ALL}"


def print_info(msg: str) -> None:
    print(style(msg, Fore.CYAN))


def print_ok(msg: str) -> None:
    print(style(msg, Fore.GREEN))


def print_warn(msg: str) -> None:
    print(style(msg, Fore.YELLOW))


def print_err(msg: str) -> None:
    print(style(msg, Fore.RED))


def print_header(msg: str) -> None:
    print(f"\n{style(f'* {msg}', Fore.WHITE, bright=True)}")


def clear_screen() -> None:
    """Clears the terminal screen and scrollback buffer."""
    print("\033[2J\033[3J\033[H", end="", flush=True)


# User Interaction
def ask_yes_no(question: str, default_yes: bool = True) -> bool:
    options = "[Y/n]" if default_yes else "[y/N]"
    default_str = "Y" if default_yes else "N"
    prompt = f"{question} (default: {default_str}) {options}: "

    while True:
        choice = input(prompt).strip().lower()
        if not choice:
            return default_yes
        if choice in ("y", "yes"):
            return True
        if choice in ("n", "no"):
            return False
        print_warn("Please answer 'y' or 'n'.")


def ask_choice[T](
    prompt: str,
    choices: Sequence[T],
    label: Callable[[T], str] = str,
) -> T | None:
    """Asks user to select from a list of choices."""
    print(prompt)
    for i, item in enumerate(choices, 1):
        print(f"  {i}. {label(item)}")
    print("  0. Cancel")

    while True:
        try:
            choice_str = input("Enter your choice: ").strip()
            choice = int(choice_str)
            if choice == 0:
                return None
            if 1 <= choice <= len(choices):
                return choices[choice - 1]
            print_warn("Invalid choice. Please enter a number from the list.")
        except ValueError:
            print_warn("Invalid input. Please enter a number.")
