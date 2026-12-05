"""Environment and .env secret loading without persisting keys into YAML."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, SecretStr

from job_crawler.config.paths import AppPaths, expand_user_path, resolve_paths

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


class SecretsConfig(BaseModel):
    """Runtime credentials loaded strictly from process env and .env files."""

    model_config = ConfigDict(frozen=True)

    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_model: str = DEFAULT_OPENAI_MODEL
    brave_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    @property
    def has_openai(self) -> bool:
        return self.openai_api_key is not None

    @property
    def has_brave(self) -> bool:
        return self.brave_api_key is not None

    @property
    def has_telegram(self) -> bool:
        return self.telegram_bot_token is not None and bool(self.telegram_chat_id)

    def get_openai_api_key(self) -> str | None:
        return self.openai_api_key.get_secret_value() if self.openai_api_key else None

    def get_brave_api_key(self) -> str | None:
        return self.brave_api_key.get_secret_value() if self.brave_api_key else None

    def get_telegram_bot_token(self) -> str | None:
        return (
            self.telegram_bot_token.get_secret_value()
            if self.telegram_bot_token
            else None
        )


def _clean_opt(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _clean_secret(value: str | None) -> SecretStr | None:
    cleaned = _clean_opt(value)
    return SecretStr(cleaned) if cleaned is not None else None


def _resolve_abs(candidate: Path, base_dir: Path) -> Path | None:
    anchored = candidate if candidate.is_absolute() else (base_dir / candidate)
    try:
        return anchored.resolve(strict=False)
    except (OSError, RuntimeError):
        return None


def candidate_env_files(
    paths: AppPaths | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> list[Path]:
    """Return ordered absolute .env lookup paths from lowest to highest precedence."""
    environ = env if env is not None else os.environ
    resolved_home = home if home is not None else Path.home()
    resolved_paths = paths or resolve_paths(env=environ, home=resolved_home)
    raw_cwd = cwd if cwd is not None else Path.cwd()
    working_dir = raw_cwd if raw_cwd.is_absolute() else (Path.cwd() / raw_cwd)

    raw_candidates: list[Path] = [
        resolved_home / ".config" / "job-crawler" / ".env",
    ]
    jc_home = (environ.get("JOB_CRAWLER_HOME") or "").strip()
    if jc_home:
        raw_candidates.append(expand_user_path(jc_home, resolved_home) / ".env")
    raw_candidates.append(expand_user_path(resolved_paths.config_env_path, resolved_home))
    raw_candidates.append(working_dir / ".env")

    # Deduplicate by resolved absolute path, keeping the highest-priority occurrence.
    deduped_reversed: list[Path] = []
    seen: set[Path] = set()
    for candidate in reversed(raw_candidates):
        resolved = _resolve_abs(candidate, working_dir)
        if resolved is None or resolved in seen:
            continue
        seen.add(resolved)
        deduped_reversed.append(resolved)
    deduped_reversed.reverse()
    return deduped_reversed


def load_secrets(
    paths: AppPaths | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> SecretsConfig:
    """Load credentials from .env files and process environment (process env wins)."""
    environ = env if env is not None else os.environ
    merged: dict[str, str] = {}

    for env_file in candidate_env_files(paths=paths, cwd=cwd, env=environ, home=home):
        try:
            if env_file.is_file():
                for key, value in dotenv_values(env_file, interpolate=False).items():
                    if value is not None:
                        merged[key] = value
        except (OSError, RuntimeError, UnicodeDecodeError):
            continue

    for key in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "BRAVE_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    ):
        if key in environ:
            merged[key] = environ[key]

    return SecretsConfig(
        openai_api_key=_clean_secret(merged.get("OPENAI_API_KEY")),
        openai_base_url=_clean_opt(merged.get("OPENAI_BASE_URL")),
        openai_model=_clean_opt(merged.get("OPENAI_MODEL")) or DEFAULT_OPENAI_MODEL,
        brave_api_key=_clean_secret(merged.get("BRAVE_API_KEY")),
        telegram_bot_token=_clean_secret(merged.get("TELEGRAM_BOT_TOKEN")),
        telegram_chat_id=_clean_opt(merged.get("TELEGRAM_CHAT_ID")),
    )
