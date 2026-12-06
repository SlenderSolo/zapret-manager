import os

from src import ui
from src.blockchecker import run_blockcheck
from src.preset_optimizer import optimize_preset
from src.service_manager import create_service, delete_service, get_service_status
from src.utils import enable_ansi_support, run_as_admin


def main_menu():
    """Displays the main menu and handles user input."""
    if os.name == "nt":
        os.system("cls")

    while True:
        print("\n===== Zapret Manager =====")
        print("1. Create/Update Service")
        print("2. Delete Service")
        print("3. Service Status")
        print("4. Optimize Preset")
        print("5. Domain Block Check")
        print("6. IP Block Check")
        print("0. Exit")
        choice = input("Select an option: ").strip()

        if choice == "1":
            create_service()
        elif choice == "2":
            delete_service()
        elif choice == "3":
            get_service_status()
        elif choice == "4":
            optimize_preset()
        elif choice == "5":
            run_blockcheck("domain")
        elif choice == "6":
            run_blockcheck("ipset")
        elif choice == "0":
            break
        else:
            ui.print_warn("Invalid option. Please try again.")

        print("-" * 40)
        input("Press Enter to continue...")
        if os.name == "nt":
            os.system("cls")


if __name__ == "__main__":
    enable_ansi_support()
    run_as_admin()
    main_menu()
    print("\nExiting program.")
