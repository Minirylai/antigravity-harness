#!/usr/bin/env python3
"""Configure optional research API keys locally without displaying them."""
import argparse
import getpass
import json
import sys
import warnings
from pathlib import Path

sys.dont_write_bytecode = True
from starter_common import ConfigError, Layout, json_data, keys_update_lock, setup_failure, update_file


PROVIDERS = {
    "1": ("exa", "exa_keys", "https://dashboard.exa.ai/", 4),
    "2": ("tavily", "tavily_keys", "https://app.tavily.com/", 4),
    "3": ("openalex", "openalex_api_key", "https://openalex.org/settings/api", 1),
}


def usable(value):
    return isinstance(value, str) and bool(value.strip()) and "REPLACE" not in value.upper()


def read_keys(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError
    except FileNotFoundError:
        data = {}
    except (UnicodeError, ValueError):
        raise ConfigError("keys.json is not a JSON object; fix it locally before using the wizard") from None
    for _, field, _, limit in PROVIDERS.values():
        values = data.get(field, [] if limit > 1 else "")
        valid = (isinstance(values, list) and len(values) <= limit and
                 all(isinstance(item, str) for item in values)) if limit > 1 else isinstance(values, str)
        if not valid:
            raise ConfigError(f"Invalid field in keys.json: {field}")
    return data


def active_keys(data, field, limit):
    values = data.get(field, [] if limit > 1 else "")
    return [item.strip() for item in (values if limit > 1 else [values]) if usable(item)]


def print_status(data):
    for name, field, _, limit in PROVIDERS.values():
        count = len(active_keys(data, field, limit))
        status = f"configured ({count}/{limit})" if count else "not configured (optional)"
        print(f"{name}: {status}")


def hidden_key():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass("Paste key (hidden, blank cancels): ").strip()
        except getpass.GetPassWarning:
            raise ConfigError("Cannot hide input here; use an interactive system terminal") from None


def configure(path, read=input, secret=hidden_key):
    data = read_keys(path)
    print_status(data)
    print("1 Exa: technical search | 2 Tavily: recent web | 3 OpenAlex: scholarly metadata | Enter: exit")
    selected = read("Provider: ").strip()
    if not selected:
        return
    if selected not in PROVIDERS:
        raise ConfigError("Choose 1, 2, or 3")
    name, field, url, limit = PROVIDERS[selected]
    print(f"Create or copy your {name} API key at {url}")
    current = active_keys(data, field, limit)
    actions = {"r": "replace all", "c": "clear"} if current else {}
    if len(current) < limit:
        actions["a"] = "add"
    print(" | ".join(f"{key}: {label}" for key, label in actions.items()) + " | Enter: cancel")
    action = read("Action: ").strip().lower()
    if not action:
        return
    if action not in actions:
        raise ConfigError("Choose one of the listed actions")
    if action in ("r", "c") and read(f"Type YES to {actions[action]} {name} keys: ") != "YES":
        return
    if action != "c":
        key = secret()
        if not key:
            return
        if not usable(key) or not key.isascii() or not key.isprintable() or any(ch.isspace() for ch in key):
            raise ConfigError("Paste one real key without spaces or line breaks")
    with keys_update_lock(path):
        latest = read_keys(path)
        existing = active_keys(latest, field, limit)
        if action == "a":
            if key in existing:
                print("Already configured; no changes.")
                return
            if len(existing) >= limit:
                raise ConfigError(f"{name} already has the maximum number of keys; rerun the wizard")
            updated = [*existing, key]
        else:
            if existing != current:
                raise ConfigError(f"{name} keys changed since confirmation; rerun the wizard")
            updated = [] if action == "c" else [key]
        latest[field] = updated if limit > 1 else (updated[0] if updated else "")
        update_file(path, json_data(latest), private=True)
    print(f"Saved local credentials for {name}. No network request was made. Reload the research MCP.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--status", action="store_true", help="Report which providers have keys; no writes or network")
    args = parser.parse_args()
    try:
        layout = Layout(args.home)
        path = layout.checked(layout.keys)
        if args.status:
            print_status(read_keys(path))
        elif not sys.stdin.isatty() or not sys.stderr.isatty():
            raise ConfigError("Open a system terminal for hidden input, or run --status")
        else:
            configure(path)
        return 0
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.")
        return 130
    except (OSError, ValueError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
