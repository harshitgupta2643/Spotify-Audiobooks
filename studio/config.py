"""Configuration loader, .env manager, and safe TOML updater."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def load_dotenv(env_path: Path, *, override: bool = False) -> None:
    """Minimal .env parser that loads keys into os.environ."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and (override or key not in os.environ):
            os.environ[key] = value


def save_dotenv_values(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append specific keys in `.env` without wiping other comments/keys."""
    existing_lines: list[str] = (
        env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    )
    remaining = {k: v for k, v in updates.items() if v is not None}
    out_lines: list[str] = []

    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                val = remaining.pop(key)
                out_lines.append(f"{key}={val}")
                os.environ[key] = val
                continue
        out_lines.append(line)

    for key, val in remaining.items():
        out_lines.append(f"{key}={val}")
        os.environ[key] = val

    env_path.write_text("\n".join(out_lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass


def _format_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format_toml_value(v) for v in value) + "]"
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def update_config_toml(config_path: Path, section_updates: dict[str, dict[str, Any]]) -> None:
    """Safely update scalar/list keys inside named TOML sections while preserving comments."""
    lines = config_path.read_text(encoding="utf-8").splitlines() if config_path.exists() else []
    current_section: str | None = None
    applied: dict[str, set[str]] = {sec: set() for sec in section_updates}
    new_lines: list[str] = []

    sec_re = re.compile(
        r"^\s*(?:\[(?P<normal>[^\[\]]+)\]|\[\[(?P<array>[^\[\]]+)\]\])\s*$"
    )
    key_re = re.compile(r"^(\s*)([A-Za-z0-9_]+)(\s*=\s*)(.*)$")

    def _flush_missing(sec: str | None) -> None:
        if sec and sec in section_updates:
            for k, v in section_updates[sec].items():
                if k not in applied[sec]:
                    new_lines.append(f"{k} = {_format_toml_value(v)}")
                    applied[sec].add(k)

    for line in lines:
        sec_m = sec_re.match(line)
        if sec_m:
            _flush_missing(current_section)
            current_section = (sec_m.group("normal") or sec_m.group("array")).strip()
            new_lines.append(line)
            continue

        if current_section and current_section in section_updates:
            key_m = key_re.match(line)
            if key_m and not line.lstrip().startswith("#"):
                key = key_m.group(2)
                if key in section_updates[current_section]:
                    val = _format_toml_value(section_updates[current_section][key])
                    new_lines.append(f"{key_m.group(1)}{key} = {val}")
                    applied[current_section].add(key)
                    continue

        new_lines.append(line)

    _flush_missing(current_section)

    for sec, kv in section_updates.items():
        missing = {k: v for k, v in kv.items() if k not in applied[sec]}
        if missing:
            new_lines.append("")
            new_lines.append(f"[{sec}]")
            for k, v in missing.items():
                new_lines.append(f"{k} = {_format_toml_value(v)}")

    config_path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")


@dataclass
class TasteProfile:
    id: str
    name: str
    weight: int = 1
    mood: str = ""
    themes: list[str] = field(default_factory=list)
    macos_voice: str = "Rishi"
    macos_hindi_voice: str = "Lekha"
    edge_voice: str = "en-IN-NeerjaNeural"
    edge_hindi_voice: str = "hi-IN-SwaraNeural"
    openai_voice: str = "alloy"
    elevenlabs_voice: str = ""
    elevenlabs_hindi_voice: str = ""
    spotify_category: str = "Fiction"
    accent_color: str = "#38bdf8"

    def voice_for_provider(self, provider: str, language: str = "en", fallback: str = "") -> str:
        lang = (language or "en").lower()
        if lang.startswith("hi"):
            mapping = {
                "macos_say": self.macos_hindi_voice,
                "edge_tts": self.edge_hindi_voice,
                "openai": self.openai_voice,
                "elevenlabs": self.elevenlabs_hindi_voice or self.elevenlabs_voice,
            }
        else:
            mapping = {
                "macos_say": self.macos_voice,
                "edge_tts": self.edge_voice,
                "openai": self.openai_voice,
                "elevenlabs": self.elevenlabs_voice,
            }
        return mapping.get(provider, "") or fallback


@dataclass
class StudioConfig:
    root_dir: Path
    config_path: Path
    raw: dict[str, Any]
    tastes: list[TasteProfile]

    @property
    def show(self) -> dict[str, Any]:
        return self.raw.get("show", {})

    @property
    def languages_cfg(self) -> dict[str, Any]:
        return self.raw.get("languages", {})

    @property
    def language_mode(self) -> str:
        mode = str(self.languages_cfg.get("mode", "both")).lower()
        return mode if mode in ("both", "alternate", "en", "hi") else "both"

    @property
    def enabled_languages(self) -> list[str]:
        mode = self.language_mode
        if mode == "en":
            return ["en"]
        if mode == "hi":
            return ["hi"]
        langs = [str(l).lower() for l in self.languages_cfg.get("enabled", ["en", "hi"])]
        clean = [l for l in langs if l in ("en", "hi")]
        return clean or ["en", "hi"]

    @property
    def currency(self) -> str:
        return str(self.show.get("currency", "INR")).upper()

    @property
    def schedule(self) -> dict[str, Any]:
        return self.raw.get("schedule", {})

    @property
    def story(self) -> dict[str, Any]:
        return self.raw.get("story", {})

    @property
    def tts(self) -> dict[str, Any]:
        return self.raw.get("tts", {})

    @property
    def publishing(self) -> dict[str, Any]:
        return self.raw.get("publishing", {})

    @property
    def spotify(self) -> dict[str, Any]:
        return self.raw.get("spotify", {})

    @property
    def weekly_review(self) -> dict[str, Any]:
        return self.raw.get("weekly_review", {})

    @property
    def dashboard(self) -> dict[str, Any]:
        return self.raw.get("dashboard", {})

    @property
    def paths(self) -> dict[str, Any]:
        return self.raw.get("paths", {})

    @property
    def data_dir(self) -> Path:
        return self.root_dir / self.paths.get("data_dir", "data")

    @property
    def output_dir(self) -> Path:
        return self.root_dir / self.paths.get("output_dir", "output")

    @property
    def audio_dir(self) -> Path:
        return self.output_dir / "audio"

    @property
    def feed_dir(self) -> Path:
        return self.output_dir / "feed"

    @property
    def audiobooks_dir(self) -> Path:
        return self.output_dir / "audiobooks"

    @property
    def reports_dir(self) -> Path:
        return self.root_dir / self.paths.get("reports_dir", "reports")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "studio.db"

    @property
    def env_path(self) -> Path:
        return self.root_dir / ".env"

    @property
    def rss_path(self) -> Path:
        return self.feed_dir / "rss.xml"

    @property
    def rss_path_en(self) -> Path:
        return self.feed_dir / "rss-en.xml"

    @property
    def rss_path_hi(self) -> Path:
        return self.feed_dir / "rss-hi.xml"

    @property
    def episodes_per_story(self) -> int:
        return max(2, int(self.schedule.get("episodes_per_story", 7)))

    @property
    def base_url(self) -> str:
        return str(self.show.get("base_url", "http://127.0.0.1:8787")).rstrip("/")

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.output_dir,
            self.audio_dir,
            self.feed_dir,
            self.audiobooks_dir,
            self.reports_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def taste_by_id(self, taste_id: str) -> TasteProfile:
        for taste in self.tastes:
            if taste.id == taste_id:
                return taste
        return self.tastes[0]

    def reload(self) -> StudioConfig:
        refreshed = load_config(root_dir=self.root_dir, config_path=self.config_path)
        self.raw = refreshed.raw
        self.tastes = refreshed.tastes
        return self


DEFAULT_TASTES = [
    TasteProfile(id="scifi_noir", name="Sci-Fi Noir", weight=2, mood="Atmospheric neon mystery", themes=["memory trade"]),
    TasteProfile(id="cozy_mystery", name="Cozy Mystery", weight=2, mood="Warm witty intrigue", themes=["seaside bookshop"]),
]


def load_config(root_dir: str | Path | None = None, config_path: str | Path | None = None) -> StudioConfig:
    root = Path(root_dir).resolve() if root_dir else Path(__file__).resolve().parent.parent
    load_dotenv(root / ".env")
    cfg_file = Path(config_path).resolve() if config_path else root / "config.toml"
    if cfg_file.exists():
        with cfg_file.open("rb") as fh:
            raw = tomllib.load(fh)
    else:
        raw = {}

    tastes: list[TasteProfile] = []
    for entry in raw.get("tastes", []):
        tastes.append(
            TasteProfile(
                id=str(entry["id"]),
                name=str(entry.get("name", entry["id"])),
                weight=max(1, int(entry.get("weight", 1))),
                mood=str(entry.get("mood", "")),
                themes=[str(t) for t in entry.get("themes", [])],
                macos_voice=str(entry.get("macos_voice", "Rishi")),
                macos_hindi_voice=str(entry.get("macos_hindi_voice", "Lekha")),
                edge_voice=str(entry.get("edge_voice", "en-IN-NeerjaNeural")),
                edge_hindi_voice=str(entry.get("edge_hindi_voice", "hi-IN-SwaraNeural")),
                openai_voice=str(entry.get("openai_voice", "alloy")),
                elevenlabs_voice=str(entry.get("elevenlabs_voice", "")),
                elevenlabs_hindi_voice=str(entry.get("elevenlabs_hindi_voice", "")),
                spotify_category=str(entry.get("spotify_category", "Fiction")),
                accent_color=str(entry.get("accent_color", "#38bdf8")),
            )
        )
    if not tastes:
        tastes = list(DEFAULT_TASTES)

    cfg = StudioConfig(root_dir=root, config_path=cfg_file, raw=raw, tastes=tastes)
    cfg.ensure_dirs()
    return cfg
