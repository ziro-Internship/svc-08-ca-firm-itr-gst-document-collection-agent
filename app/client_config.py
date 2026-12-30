"""Load and validate client-specific deployment configuration."""

import os
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "client.yaml"


def load_client_config(path: Path | str | None = None) -> dict[str, Any]:
    """Load client settings from YAML and validate required fields."""

    config_path = Path(path) if path is not None else CONFIG_PATH

    try:
        with config_path.open("r", encoding="utf-8") as file:
            config = yaml.safe_load(file)
    except OSError as exc:
        raise RuntimeError(
            f"Unable to read client configuration: {config_path}"
        ) from exc
    except yaml.YAMLError as exc:
        raise RuntimeError("Invalid client configuration YAML.") from exc

    if not isinstance(config, dict):
        raise RuntimeError("Client configuration must be a YAML mapping.")

    firm_id = config.get("firm_id")
    firm_name = config.get("firm_name")

    if not isinstance(firm_id, str) or not firm_id.strip():
        raise RuntimeError("A valid firm_id is required in client.yaml.")

    if not isinstance(firm_name, str) or not firm_name.strip():
        raise RuntimeError("A valid firm_name is required in client.yaml.")

    approvals = config.get("needs_approval", [])

    if not isinstance(approvals, list):
        raise RuntimeError("needs_approval must be a list.")

    config["firm_id"] = firm_id.strip()
    config["firm_name"] = firm_name.strip()
    config["needs_approval"] = approvals

    return config


def configured_firm_id() -> str:
    """Return the configured firm ID, allowing an environment override."""

    env_firm_id = os.getenv("CA_FIRM_ID", "").strip()

    if env_firm_id:
        return env_firm_id

    return load_client_config()["firm_id"]
