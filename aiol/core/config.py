"""
AIOL Shared Configuration Loader
Loads config.yaml and provides typed access to all settings.
"""
import os
import yaml
from pathlib import Path

_CONFIG_PATH = Path(__file__).parent.parent / "config" / "system.yaml"
_config: dict = {}


def load_config(path: str = None) -> dict:
    global _config
    cfg_path = Path(path) if path else _CONFIG_PATH
    with open(cfg_path, "r") as f:
        _config = yaml.safe_load(f)
    return _config


def get(section: str, key: str = None, default=None):
    if not _config:
        load_config()
    section_data = _config.get(section, {})
    if key is None:
        return section_data
    return section_data.get(key, default)


def port(service: str) -> int:
    if not _config:
        load_config()
    return _config["ports"][service]


def data_dir() -> Path:
    if not _config:
        load_config()
    d = Path(_config["system"]["data_dir"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_dir() -> Path:
    if not _config:
        load_config()
    d = Path(_config["system"]["log_dir"])
    d.mkdir(parents=True, exist_ok=True)
    return d
