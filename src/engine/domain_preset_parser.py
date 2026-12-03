from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class DomainPreset:
    """Represents a single domain preset."""

    name: str
    domains: list[str]


class DomainPresetParser:
    """Parses domain presets from a text file."""

    def __init__(self, preset_file_path: Path):
        self.preset_file_path = preset_file_path
        self.presets: dict[str, list[DomainPreset]] = {"domain": [], "ipset": []}
        self._load_presets()

    def _load_presets(self) -> None:
        """Loads and parses the preset file."""
        if not self.preset_file_path.exists():
            return

        try:
            lines = [line.strip() for line in self.preset_file_path.read_text(encoding="utf-8").splitlines()]
            self._parse_lines(lines)
        except (OSError, UnicodeError) as e:
            print(f"Warning: Error loading domain presets: {e}")

    def _parse_lines(self, lines: list[str]) -> None:
        """Parses lines into presets."""
        current_section: str | None = None
        preset_name: str | None = None
        domains: list[str] = []

        for line in lines:
            if not line or line.startswith("#"):
                continue

            if line.startswith("--") and line.endswith("--"):
                section_name = line.strip("-").strip().lower()
                if section_name:
                    self._save_preset(current_section, preset_name, domains)
                    preset_name = None
                    domains = []
                    current_section = self._normalize_section(section_name)
                continue

            if line.startswith("[") and line.endswith("]"):
                self._save_preset(current_section, preset_name, domains)
                preset_name = line[1:-1].strip() or None
                domains = []
                continue

            if current_section and preset_name:
                domains.append(line)

        self._save_preset(current_section, preset_name, domains)

    def _normalize_section(self, section_name: str) -> str | None:
        """Converts section name to normalized form."""
        if "domain" in section_name:
            return "domain"
        if "ipset" in section_name:
            return "ipset"
        return None

    def _save_preset(self, section: str | None, name: str | None, domains: list[str]) -> None:
        """Saves a preset if valid."""
        if section and name and domains:
            self.presets[section].append(DomainPreset(name, domains.copy()))

    def get_presets_for_mode(self, mode: str) -> list[DomainPreset]:
        """Returns all presets for the given mode, plus a 'Custom' preset."""
        mode_presets = self.presets.get(mode.lower(), [])
        return [*mode_presets, DomainPreset("Custom", [])]

    def get_preset_by_name(self, mode: str, preset_name: str) -> DomainPreset | None:
        """Returns a specific preset by name for the given mode."""
        return next(
            (p for p in self.get_presets_for_mode(mode) if p.name == preset_name),
            None,
        )
