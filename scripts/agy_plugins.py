#!/usr/bin/env python3
"""Show the four official recommendations from the local plugin catalog."""
import argparse
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from starter_common import ROOT, Layout, json_object, setup_failure

DEFAULT_MARKETPLACES = ("antigravity-plugins-official",)

import json

def _nonempty_text(value: Any) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _read_json_object(path: Path) -> dict[str, Any]:
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return obj


def _read_optional_json_object(path: Path) -> dict[str, Any]:
    try:
        return _read_json_object(path)
    except (OSError, ValueError):
        return {}


def _load_marketplace_catalog(path: Path) -> dict[str, dict[str, Any]]:
    catalog: dict[str, dict[str, Any]] = {}
    plugins = _read_optional_json_object(path).get("plugins")
    for entry in plugins if isinstance(plugins, list) else ():
        if not isinstance(entry, dict):
            continue
        version = _nonempty_text(entry.get("version"))
        if not version:
            continue
        for field in ("id", "name"):
            key = _nonempty_text(entry.get(field))
            if key:
                catalog[key] = entry
    return catalog


def discover_plugins(home: Path) -> list[dict[str, Any]]:
    """Discover installed marketplace plugins and match them against cached catalogs."""
    cfg_path = home / ".gemini" / "config" / "config.json"
    if not cfg_path.is_file():
        return []
    cfg = _read_json_object(cfg_path)
    plugins_obj = cfg.get("plugins")
    if plugins_obj is None:
        return []
    if not isinstance(plugins_obj, dict):
        raise ValueError("Expected 'plugins' in config.json to be a JSON object")

    cache_dir = home / ".gemini" / "antigravity" / "cache" / "marketplaces"
    market_paths: dict[str, Path] = {}
    if cache_dir.is_dir():
        for mp_file in sorted(cache_dir.glob("*/marketplace.json")):
            if mp_file.is_file():
                market_paths[mp_file.parent.name] = mp_file

    catalogs: dict[str, dict[str, dict[str, Any]]] = {}
    records: list[dict[str, Any]] = []

    for name, info in sorted(plugins_obj.items()):
        if not isinstance(info, dict):
            continue
        origin = info.get("installedFrom")
        if not isinstance(origin, dict):
            continue
        plugin_id = _nonempty_text(origin.get("id"))
        marketplace = _nonempty_text(origin.get("marketplace"))
        installed_version = _nonempty_text(origin.get("version"))
        if not any((plugin_id, marketplace, installed_version)):
            continue

        enabled = bool(info.get("enabled", True))
        prefix, sep, short_id = (plugin_id or "").partition("/plugin/")
        source_market = marketplace or (prefix if sep else None)

        if source_market:
            candidate_groups: tuple[tuple[str, ...], ...] = ((source_market,),)
        else:
            extra_markets = tuple(
                m for m in sorted(market_paths) if m not in DEFAULT_MARKETPLACES
            )
            candidate_groups = (DEFAULT_MARKETPLACES, extra_markets)

        matched_market: str | None = None
        matched_entry: dict[str, Any] | None = None
        for group in candidate_groups:
            matches: list[tuple[str, dict[str, Any]]] = []
            for market in group:
                if market not in market_paths:
                    continue
                if market not in catalogs:
                    catalogs[market] = _load_marketplace_catalog(market_paths[market])
                catalog = catalogs[market]
                entry = next(
                    (catalog[k] for k in (plugin_id, short_id, name) if k and k in catalog),
                    None,
                )
                if entry is not None:
                    matches.append((market, entry))
            if len(matches) == 1:
                matched_market, matched_entry = matches[0]
                break
            if len(matches) > 1:
                break

        marketplace_version = (
            _nonempty_text(matched_entry.get("version")) if matched_entry else None
        )
        raw_source = (
            matched_entry.get("source")
            if matched_entry and isinstance(matched_entry.get("source"), dict)
            else None
        )
        resolved_marketplace = marketplace or matched_market or source_market
        update_available = (
            installed_version is not None
            and marketplace_version is not None
            and installed_version != marketplace_version
        )

        records.append(
            {
                "name": name,
                "enabled": enabled,
                "installed_version": installed_version,
                "marketplace_version": marketplace_version,
                "update_available": update_available,
                "marketplace": resolved_marketplace,
                "_marketplace_id": plugin_id,
                "_source": raw_source,
            }
        )

    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    try:
        plan = json_object(ROOT / "manifest/plugins.json")["antigravity"]["enabled_plugins"]
        installed = {p["name"]: p for p in discover_plugins(Layout(args.home).home)}
        for item in plan:
            name = item["name"]
            record = installed.get(name)
            status = "not installed" if record is None else "enabled" if record["enabled"] else "disabled"
            if record and record["update_available"]:
                status += "; update listed in local catalog"
            print(f"{name}: {status}")
        print("Use Antigravity Customizations > Plugins to install/update official plugins.")
        return 0
    except (OSError, ValueError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
