"""Plugin discovery: external packages attach commands via entry points.

Plugins register through the ``shuhpc.plugins`` group and can be written in either
of two ways:

1. a module-level ``register(app)`` function that registers with ``app.command()`` /
   ``app.add_typer()`` itself;
2. a module-level ``app`` that is a ``typer.Typer`` instance, mounted as ``shuhpc <plugin name>``.

A failing plugin only produces a warning; it does not affect main CLI startup.
"""

from __future__ import annotations

import logging
from importlib.metadata import EntryPoint, entry_points
from typing import Any

import typer

GROUP = "shuhpc.plugins"
log = logging.getLogger("shuhpc.plugins")

_loaded: list[str] = []
_failed: dict[str, str] = {}


def available() -> list[EntryPoint]:
    """List installed plugin entry points (without loading them)."""
    eps = entry_points()
    if hasattr(eps, "select"):
        return list(eps.select(group=GROUP))
    return list(eps.get(GROUP, []))


def load(app: Any) -> list[str]:
    """Load all plugins and return the names successfully mounted."""
    global _loaded, _failed
    _loaded, _failed = [], {}
    for ep in available():
        try:
            plugin = ep.load()
            if hasattr(plugin, "register"):
                plugin.register(app)
            elif isinstance(plugin, typer.Typer):
                app.add_typer(plugin, name=ep.name.replace("_", "-"))
            else:
                raise TypeError(
                    "plugin has neither register(app) nor a typer.Typer instance named app"
                )
        except Exception as exc:  # noqa: BLE001 - one broken plugin must not bring down the CLI
            _failed[ep.name] = str(exc)
            log.warning("plugin %s failed to load: %s", ep.name, exc)
            continue
        _loaded.append(ep.name)
    return list(_loaded)


def status() -> dict[str, Any]:
    """Lists of loaded/failed plugins, for ``shuhpc plugins list``."""
    return {
        "group": GROUP,
        "available": [ep.name for ep in available()],
        "loaded": list(_loaded),
        "failed": dict(_failed),
    }
