"""Where the adapter reads its secrets from, and the shape of its SQLite state.

The bot token and the webhook secret live in `~/.config/airlie/telegram.env` (0600), the same file
shape the Job Bus bridge uses for its worker secret; the process environment overrides the file only
when a deployment says so. The raw adapter credential (`airlie_token`) is held here, not in the auth
database: auth keeps only its SHA-256 digest (auth/store.py), and the file the adapter keeps is the
single copy, chmod 0600.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

from airlie.config.schema import AirlieConfig, TelegramSpec
from airlie.serve.telegram.errors import TelegramError


def telegram_dotenv_path() -> Path:
    """~/.config/airlie/telegram.env — the adapter's secrets only."""
    return Path.home() / ".config" / "airlie" / "telegram.env"


def credential_env(spec: TelegramSpec, env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Merge the process env with telegram.env (file keys win, as with the bridge), warning when either
    file is group- or world-readable. Tests pass `env` to skip the file entirely."""
    from airlie.story.jira import read_dotenv

    path = telegram_dotenv_path()
    if env is None:
        env = {k: v for k, v in os.environ.items() if v}
        file_vals = read_dotenv(path)
        if file_vals:
            env = dict(env)
            env.update(file_vals)
        try:
            if path.is_file() and path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH):
                import warnings

                warnings.warn(f"{path} is readable by group or others: chmod 600 {path}", stacklevel=2)
        except OSError:
            pass
    return env


def _secret(spec: TelegramSpec, direct: SecretStr | None, env_name: str, env: Mapping[str, str]) -> str:
    """The environment wins over the SecretStr in airlie.local.yaml; a missing one is a startup error."""
    from_env = (env.get(env_name) or "").strip()
    if from_env:
        return from_env
    if direct is not None:
        value = direct.get_secret_value().strip()
        if value:
            return value
    raise TelegramError(f"set {env_name} (export it, or put it in {telegram_dotenv_path()} with chmod 600)")


def bot_token(spec: TelegramSpec, env: Mapping[str, str] | None = None) -> str:
    return _secret(spec, spec.bot_token, spec.bot_token_env, env or credential_env(spec, env))


def webhook_secret(spec: TelegramSpec, env: Mapping[str, str] | None = None) -> str:
    return _secret(spec, spec.webhook_secret, spec.webhook_secret_env, env or credential_env(spec, env))


def state_path(cfg: AirlieConfig) -> Path:
    """Where the adapter's SQLite state lives: telegram.state_file, else the shared state dir."""
    spec = cfg.telegram
    if spec.state_file is not None:
        return spec.state_file.expanduser()
    return cfg.observability.state_dir.expanduser() / "telegram.sqlite"
