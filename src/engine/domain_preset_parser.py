from dataclasses import dataclass
from pathlib import Path

import config

_DEFAULT_SOURCE = "__default__"


def _match_target(
    test_type: str,
    *,
    is_youtube: bool = False,
    is_ipset: bool = False,
) -> tuple[str, str]:
    """Maps protocol/category to a (mode, name) target source."""
    match (test_type, is_youtube, is_ipset):
        case (_, _, True):
            return ("ipset", "Base")
        case ("https_tls13", True, False):
            return ("domain", "Youtube")
        case ("https_tls13", False, False):
            return ("domain", "Discord")
        case ("http3", True, False):
            return ("domain", "Youtube QUIC")
        case _:
            return (_DEFAULT_SOURCE, config.DEFAULT_DOMAIN)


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
            (p for p in self.presets.get(mode.lower(), ()) if p.name == preset_name),
            None,
        )

    def _collect_domains(self, *sources: tuple[str, str], strip_path: bool = False) -> list[str]:
        """Collects unique domains from target sources, preserving order."""
        raw: list[str] = []
        for mode, name in sources:
            if mode == _DEFAULT_SOURCE:
                raw.append(name)
            elif preset := self.get_preset_by_name(mode, name):
                raw.extend(preset.domains)

        items = (d.partition("/")[0] for d in raw) if strip_path else raw
        return list(dict.fromkeys(d for d in items if d))

    def resolve_rule_target(
        self,
        test_type: str,
        *,
        is_youtube: bool = False,
        is_ipset: bool = False,
    ) -> tuple[list[str], str] | None:
        """Resolves (domains, target_name) for a preset rule, or None if unavailable."""
        source = _match_target(test_type, is_youtube=is_youtube, is_ipset=is_ipset)
        domains = self._collect_domains(source)
        return (domains, source[1]) if domains else None

    def get_preset_test_domains(self) -> dict[str, list[str]]:
        """Returns deduplicated test domains per protocol for full-preset testing."""
        return {
            "http": self._collect_domains(_match_target("http")),
            "https_tls13": self._collect_domains(
                _match_target("https_tls13", is_youtube=True),
                _match_target("https_tls13"),
                _match_target("https_tls13", is_ipset=True),
            ),
            "http3": self._collect_domains(
                _match_target("http3"),
                _match_target("http3", is_youtube=True),
            ),
        }

    def get_general_hostlist_domains(self) -> list[str]:
        """Returns deduplicated hostnames (without paths) for replacing list-general.txt."""
        return self._collect_domains(
            _match_target("http"),
            _match_target("https_tls13"),
            _match_target("http3"),
            strip_path=True,
        )
