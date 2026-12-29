"""Configuration and compliance loaders."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"


def load_env() -> None:
    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        load_dotenv(env_path)


def _read_yaml(name: str) -> Dict[str, Any]:
    path = CONFIG_DIR / name
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_settings() -> Dict[str, Any]:
    return _read_yaml("settings.yaml")


def load_stoplist() -> Dict[str, Any]:
    return _read_yaml("compliance_stoplist.yaml")


def load_niches() -> Dict[str, Any]:
    return _read_yaml("niches.yaml").get("niches", {})


def resolve_path(rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else ROOT_DIR / p
