from collections.abc import Callable

import config
from src import ui
from src.blockchecker import run_blockcheck
from src.preset_fixer import fix_preset
from src.preset_tester import test_presets
from src.service_manager import ServiceInfo, create_service, delete_service, get_active_info
from src.utils import enable_ansi_support, run_as_admin


def _service_badge(info: ServiceInfo) -> ui.StatusBadge:
    if not info.exists:
        return ui.StatusBadge("○ NOT INSTALLED", ui.Fore.GRAY)
    color = ui.Fore.GREEN if info.status == "RUNNING" else ui.Fore.YELLOW
    tag = f" ({info.name})" if info.name != config.SERVICE_NAME else ""
    detail = "" if info.preset == "Unknown" else info.preset
    return ui.StatusBadge(f"● {info.status}{tag}", color, detail)


def _build_sections(info: ServiceInfo) -> list[ui.MenuSection[Callable[[], None]]]:
    return [
        ui.MenuSection(
            "Service",
            [
                ui.MenuItem(
                    create_service,
                    "Create / Update Service",
                    "Install and start the service from a preset",
                ),
                ui.MenuItem(
                    delete_service,
                    "Delete Service",
                    "Stop Zapret and remove the service",
                    muted=not info.exists,
                ),
            ],
        ),
        ui.MenuSection(
            "Tools",
            [
                ui.MenuItem(
                    test_presets,
                    "Test Presets",
                    "Test all presets",
                ),
                ui.MenuItem(
                    fix_preset,
                    "Fix Preset",
                    "Test a preset and replace broken rules",
                ),
                ui.MenuItem(
                    lambda: run_blockcheck("domain"),
                    "Domain Blockcheck",
                    "Find working strategies for selected domains",
                ),
                ui.MenuItem(
                    lambda: run_blockcheck("ipset"),
                    "IP Blockcheck",
                    "Find working strategies for an ipset",
                ),
            ],
        ),
    ]


def main_menu() -> None:
    """Displays the main menu and handles user input."""
    while True:
        ui.clear_screen()
        info = get_active_info()
        try:
            action = ui.run_menu("Zapret Manager", _build_sections(info), status=_service_badge(info))
        except KeyboardInterrupt:
            break

        if not action:
            break

        ui.clear_screen()
        try:
            action()
        except KeyboardInterrupt:
            ui.print_warn("\nCancelled by user.")

        ui.pause()


if __name__ == "__main__":
    enable_ansi_support()
    run_as_admin()
    main_menu()
    print()
