"""Loads config.yaml and applies environment variable overrides."""
import copy
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

log = logging.getLogger(__name__)

ENV_PREFIX = "PULSE__"
DEFAULT_CONFIG_PATH = "config.yaml"

DEFAULTS: Dict[str, Any] = {
    "app": {
        "name": "Pulse",
        "secret_key": None,
        "debug": False,
        "session_cookie_secure": False,
        "session_lifetime_minutes": 480,
        "theme": "aurora",
        "timezone": "Asia/Dubai",
        "timezone_label": "GST",
    },
    "mongo": {
        "uri": "mongodb://localhost:27017",
        "db_name": "pulse",
        "server_selection_timeout_ms": 5000,
    },
    "storage": {"upload_path": "./storage/uploads", "export_path": "",
                "max_upload_mb": 25},
    # Outgoing mail (Email ticket). host empty = emailing is switched off.
    "mail": {"host": "", "port": 25, "starttls": True, "ssl": False, "username": "", "password": "",
             "from_address": "", "from_name": "Pulse", "base_url": "", "timeout_seconds": 20},
    # Nightly backups (pulse-backup service). mongodump / mongorestore: full paths, or empty = on PATH.
    "backup": {"path": "/home/pulse-system-backup", "mongodump": "", "mongorestore": ""},
    "bootstrap_admin": {"username": None, "password": None, "display_name": "Super Admin"},
    "logging": {"level": "INFO"},
}


class ConfigError(RuntimeError):
    pass


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _coerce(raw: str, current: Any) -> Any:
    """Convert an env string to the type of the value it replaces."""
    if isinstance(current, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        try:
            return int(raw)
        except ValueError:
            raise ConfigError("Expected an integer, got %r" % raw)
    return raw


def _apply_env(cfg: Dict[str, Any], environ) -> Dict[str, Any]:
    for name, raw in environ.items():
        if not name.startswith(ENV_PREFIX):
            continue
        parts = [p.lower() for p in name[len(ENV_PREFIX):].split("__") if p]
        if len(parts) != 2:
            log.warning("Ignoring env override %s: expected PULSE__SECTION__KEY", name)
            continue
        section, key = parts
        cfg.setdefault(section, {})
        cfg[section][key] = _coerce(raw, cfg[section].get(key))
    return cfg


def load_config(path: Optional[str] = None, environ=None,
                overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the merged config: defaults < YAML file < environment < overrides."""
    environ = os.environ if environ is None else environ
    path = path or environ.get("PULSE_CONFIG") or DEFAULT_CONFIG_PATH
    file_cfg: Dict[str, Any] = {}
    p = Path(path)
    if p.is_file():
        with p.open("r", encoding="utf-8") as fh:
            file_cfg = yaml.safe_load(fh) or {}
        if not isinstance(file_cfg, dict):
            raise ConfigError("%s must contain a mapping at the top level" % path)
        log.info("Loaded configuration from %s", p.resolve())
    else:
        log.warning("Config file %s not found; using defaults and environment", path)

    cfg = _deep_merge(DEFAULTS, file_cfg)
    cfg = _apply_env(cfg, environ)
    if overrides:
        cfg = _deep_merge(cfg, overrides)
    return cfg
