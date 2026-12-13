"""Serialization contracts for the data models."""

from __future__ import annotations

import json

from shuhpc.client import PodTemplate


def test_template_excludes_icon_field() -> None:
    """icon is a ~8 KB base64 PNG; exporting it would bloat gpu templates --json to megabytes."""
    tpl = PodTemplate.model_validate(
        {
            "id": 1,
            "name": "A100",
            "cpu": 8,
            "gpu": 1,
            "icon": "data:image/png;base64," + "A" * 8000,
        }
    )
    assert tpl.icon is not None, "the field itself should remain for on-demand access"
    dumped = tpl.model_dump(exclude_none=True)
    assert "icon" not in dumped, "model_dump must exclude icon"
    assert "A" * 200 not in json.dumps(dumped), "the base64 payload should not appear in output"


def test_template_keeps_business_fields() -> None:
    tpl = PodTemplate.model_validate({"id": 7, "name": "4090", "gpu": 2, "enabled": True})
    dumped = tpl.model_dump(exclude_none=True)
    assert dumped["id"] == 7
    assert dumped["name"] == "4090"
    assert dumped["gpu"] == 2
    assert dumped["enabled"] is True
