"""Tests for client configuration and firm swapping."""

import json

import yaml

from app import client_config
from app.tools.example_tool import lookup_client


def test_load_default_client_configuration():
    config = client_config.load_client_config()

    assert config["firm_id"] == "F001"
    assert config["firm_name"] == "ABC Tax Consultants"
    assert "send_message" in config["needs_approval"]


def test_environment_firm_id_override(monkeypatch):
    monkeypatch.setenv("CA_FIRM_ID", "F002")

    assert client_config.configured_firm_id() == "F002"


def test_swap_configuration_between_two_firms(tmp_path, monkeypatch):
    config_path = tmp_path / "client.yaml"
    monkeypatch.setattr(client_config, "CONFIG_PATH", config_path)
    monkeypatch.delenv("CA_FIRM_ID", raising=False)

    # First deployment: ABC Tax Consultants
    config_path.write_text(
        yaml.safe_dump({
            "firm_id": "F001",
            "firm_name": "ABC Tax Consultants",
            "needs_approval": ["send_message"],
        }),
        encoding="utf-8",
    )

    first_firm_id = client_config.configured_firm_id()

    first_result = json.loads(
        lookup_client.invoke({
            "client_id": "C0001",
            "firm_id": first_firm_id,
        })
    )

    assert first_firm_id == "F001"
    assert first_result["client"]["firm_id"] == "F001"

    # Second deployment: Bright Tax Services
    config_path.write_text(
        yaml.safe_dump({
            "firm_id": "F002",
            "firm_name": "Bright Tax Services",
            "needs_approval": ["send_message"],
        }),
        encoding="utf-8",
    )

    second_firm_id = client_config.configured_firm_id()

    second_result = json.loads(
        lookup_client.invoke({
            "client_id": "C0003",
            "firm_id": second_firm_id,
        })
    )

    assert second_firm_id == "F002"
    assert second_result["client"]["firm_id"] == "F002"

    # Confirm that the second firm cannot retrieve the first firm's client.
    blocked_result = json.loads(
        lookup_client.invoke({
            "client_id": "C0001",
            "firm_id": second_firm_id,
        })
    )

    assert blocked_result["error"] == "Client not found"