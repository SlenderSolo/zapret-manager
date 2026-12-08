from collections.abc import Callable

from src import ui
from src.blockchecker import run_blockcheck
from src.preset_optimizer import optimize_preset
from src.service_manager import create_service, delete_service, get_service_status
from src.utils import enable_ansi_support, run_as_admin

MENU_ITEMS: dict[str, tuple[str, Callable[[], None]]] = {
    "1": ("Create/Update Service", create_service),
    "2": ("Delete Service", delete_service),
    "3": ("Service Status", get_service_status),
    "4": ("Optimize Preset", optimize_preset),
    "5": ("Domain Blockcheck", lambda: run_blockcheck("domain")),
    "6": ("IP Blockcheck", lambda: run_blockcheck("ipset")),
}


def main_menu() -> None:
    """Displays the main menu and handles user input."""
    ui.clear_screen()

    while True:
        print("\n===== Zapret Manager =====")
        for key, (label, _) in MENU_ITEMS.items():
            print(f"{key}. {label}")
        print("0. Exit")
        choice = input("Select an option: ").strip()

        if choice == "0":
            break
        if item := MENU_ITEMS.get(choice):
            _, action = item
            action()
        else:
            ui.print_warn("Invalid option. Please try again.")

        print("-" * 40)
        input("Press Enter to continue...")
        ui.clear_screen()


if __name__ == "__main__":
    enable_ansi_support()
    run_as_admin()
    main_menu()
    print("\nExiting program.")
