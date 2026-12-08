"""Resolve process-local LearningOS configuration."""

import os
from pathlib import Path
from typing import Literal


def _learning_path(variable: str, *parts: str) -> Path:
    configured = os.environ.get(variable)
    if configured is not None:
        return Path(configured).expanduser()
    return Path.home().joinpath("LearningOS", *parts)


def database_path() -> Path:
    return _learning_path("LEARNING_DB_PATH", "data", "state.db")


def vault_path() -> Path:
    return _learning_path("LEARNING_VAULT_PATH", "vault")


def host_profile() -> Literal["antigravity", "headless"]:
    profile = os.environ.get("LEARNING_HOST_PROFILE", "antigravity")
    if profile == "antigravity":
        return "antigravity"
    if profile == "headless":
        return "headless"
    raise ValueError(f"Unknown LEARNING_HOST_PROFILE: {profile!r}")


def disabled_tools() -> tuple[str, ...]:
    return tuple(name for part in os.environ.get("LEARNING_DISABLED_TOOLS", "").split(",")
                 if (name := part.strip()))


def read_only_mode() -> bool:
    return os.environ.get("LEARNING_READ_ONLY", "").strip().lower() in ("1", "true", "yes")
