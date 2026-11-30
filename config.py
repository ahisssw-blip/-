"""Centralized bot configuration loading."""

import json
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=False)
CONFIG_FILE = BASE_DIR / "config.json"
CHANNELS_FILE = BASE_DIR / "channels.json"
DB_PATH = Path(os.environ.get("BOT_DATABASE_PATH", str(BASE_DIR / "database.db"))).expanduser()
logger = logging.getLogger(__name__)


class ConfigurationError(ValueError):
    """Raised when runtime configuration cannot be used safely."""


def normalize_bot_username(value: str | None) -> str:
    """Return only a Telegram username, never a URL, query, or fragment."""
    raw = str(value or "").strip()
    if "://" in raw:
        parsed = urlparse(raw)
        raw = parsed.path
    raw = raw.split("?", 1)[0].split("#", 1)[0].strip().strip("/").lstrip("@")
    return raw


def load_config() -> dict[str, Any]:
    """Load JSON configuration and apply environment overrides without logging secrets."""
    if not CONFIG_FILE.exists():
        data: dict[str, Any] = {}
    else:
        try:
            with CONFIG_FILE.open("r", encoding="utf-8") as config_file:
                data = json.load(config_file)
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigurationError("config.json is unreadable or invalid JSON") from exc
        if not isinstance(data, dict):
            raise ConfigurationError("The root of config.json must be an object")

    token = os.environ.get("BOT_TOKEN")
    if token is not None:
        data["TOKEN"] = token
    admin_ids = os.environ.get("BOT_ADMIN_IDS")
    if admin_ids is not None:
        data["ADMIN_IDS"] = [item.strip() for item in admin_ids.split(",") if item.strip()]
    owner_id = os.environ.get("BOT_OWNER_ID")
    if owner_id is not None:
        data["OWNER_ID"] = owner_id
    return data


def validate_config(config: dict[str, Any]) -> None:
    """Fail fast on missing credentials or malformed identifiers before startup side effects."""
    token = config.get("TOKEN")
    if (
        not isinstance(token, str)
        or not token.strip()
        or "سأعدل" in token
        or token.startswith("REPLACE_")
    ):
        raise ConfigurationError("BOT_TOKEN/TOKEN is missing or still a placeholder")

    admin_ids = config.get("ADMIN_IDS", [])
    if not isinstance(admin_ids, list) or not admin_ids:
        raise ConfigurationError(
            "ADMIN_IDS/BOT_ADMIN_IDS must contain at least one numeric Telegram user ID"
        )
    for value in admin_ids:
        if isinstance(value, bool) or not str(value).lstrip("-").isdigit():
            raise ConfigurationError("ADMIN_IDS/BOT_ADMIN_IDS contains a non-numeric value")
        if int(value) == 0:
            raise ConfigurationError("ADMIN_IDS/BOT_ADMIN_IDS cannot contain zero")

    owner_id = config.get("OWNER_ID")
    if owner_id is not None:
        if isinstance(owner_id, bool) or not str(owner_id).lstrip("-").isdigit():
            raise ConfigurationError("OWNER_ID/BOT_OWNER_ID must be numeric")
        if int(owner_id) == 0:
            raise ConfigurationError("OWNER_ID/BOT_OWNER_ID cannot be zero")


def load_public_channels() -> list[dict[str, str]]:
    """Load configured public channels; malformed entries are ignored."""
    if not CHANNELS_FILE.exists():
        return []
    try:
        with CHANNELS_FILE.open("r", encoding="utf-8") as channels_file:
            data = json.load(channels_file)
        channels = data.get("channels", []) if isinstance(data, dict) else []
        if not isinstance(channels, list):
            return []
        return [
            channel
            for channel in channels
            if isinstance(channel, dict)
            and isinstance(channel.get("name"), str)
            and isinstance(channel.get("url"), str)
        ]
    except (OSError, json.JSONDecodeError):
        logger.exception("Unable to load channels.json")
        return []


def load_single_private_channels() -> list[dict[str, str]]:
    """تحميل القنوات الخاصة المعروضة في زر الاشتراك بقناة خاصة واحدة."""
    if not CHANNELS_FILE.exists():
        return []
    try:
        with CHANNELS_FILE.open("r", encoding="utf-8") as channels_file:
            data = json.load(channels_file)

        channels = data.get("single_private_channels", []) if isinstance(data, dict) else []
        if not isinstance(channels, list):
            return []

        return [
            channel
            for channel in channels
            if isinstance(channel, dict)
            and isinstance(channel.get("name"), str)
            and isinstance(channel.get("url"), str)
        ]
    except (OSError, json.JSONDecodeError):
        logger.exception("Unable to load single private channels from channels.json")
        return []


CFG = load_config()
TOKEN = str(CFG.get("TOKEN") or "")
BACKUP_BOT_TOKEN = str(os.environ.get("BACKUP_BOT_TOKEN", CFG.get("BACKUP_BOT_TOKEN", "")) or "")
BACKUP_BOT_ENABLED = os.environ.get("BACKUP_BOT_ENABLED", "1").strip() == "1"
BACKUP_BOT_USERNAME = normalize_bot_username(
    os.environ.get("BACKUP_BOT_USERNAME", CFG.get("BACKUP_BOT_USERNAME", ""))
)
PRIMARY_BOT_USERNAME = normalize_bot_username(
    os.environ.get("PRIMARY_BOT_USERNAME", CFG.get("PRIMARY_BOT_USERNAME", ""))
)
_admin_ids = CFG.get("ADMIN_IDS", [])
if not isinstance(_admin_ids, list):
    logger.warning("ADMIN_IDS must be a list; using an empty admin list")
    _admin_ids = []
ADMIN_IDS = [int(value) for value in _admin_ids if str(value).lstrip("-").isdigit()]


def _int_setting(name: str, default: int = 0) -> int:
    env_name = f"BOT_{name}"
    try:
        return int(os.environ.get(env_name, os.environ.get(name, CFG.get(name, default))))
    except (TypeError, ValueError):
        logger.warning("Invalid integer configuration for %s; using default", name)
        return default


OWNER_ID = _int_setting("OWNER_ID", ADMIN_IDS[0] if ADMIN_IDS else 0)
CHANNEL_ID = _int_setting("CHANNEL_ID")
CHANNEL_LINK = str(CFG.get("CHANNEL_LINK", ""))
BACKUP_CH_ID = _int_setting("BACKUP_CHANNEL_ID", CHANNEL_ID)
SUPPORT = CFG.get("SUPPORT", {}) if isinstance(CFG.get("SUPPORT", {}), dict) else {}
WALLETS = CFG.get("WALLETS", {}) if isinstance(CFG.get("WALLETS", {}), dict) else {}
SUBS = CFG.get("SUBSCRIPTIONS", {}) if isinstance(CFG.get("SUBSCRIPTIONS", {}), dict) else {}
BTNS = CFG.get("BUTTONS", {}) if isinstance(CFG.get("BUTTONS", {}), dict) else {}
TELEGRAM_CONTACT = str(CFG.get("TELEGRAM_CONTACT", "https://t.me/your_support_username"))
