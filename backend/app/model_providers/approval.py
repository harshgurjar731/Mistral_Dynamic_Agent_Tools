"""
The "Approved models" rule and connected models.

The rule names the models agents may run on, in every workspace. A connected model
is not exempt from it: an admin approves the models when connecting them, or later.
"""

from __future__ import annotations

from typing import Optional


def _rules() -> list[dict]:
    """The rules that restrict every agent's model. An empty list restricts nothing."""
    from app.rules import store

    return [r for r in store.list_rules("agent")
            if r["type"] == "approved_models" and r["enabled"] and r["always_on"] and r["params"].get("models")]


def rule_name() -> Optional[str]:
    return next((r["name"] for r in _rules()), None)


def _names(row: dict) -> list[str]:
    return [f"{row['slug']}:{m['id']}" for m in row["models"]]


def unapproved(row: dict, rules: Optional[list[dict]] = None) -> list[str]:
    """The ids of a connection's models that agents may not run on."""
    rules = _rules() if rules is None else rules
    return [m["id"] for m, name in zip(row["models"], _names(row))
            if any(name not in r["params"]["models"] for r in rules)]


def approve(row: dict) -> list[str]:
    """Add a connection's models to the rule. Returns the names that were added."""
    from app.rules import store

    added: dict[str, None] = {}
    for rule in _rules():
        models = rule["params"]["models"]
        new = [n for n in _names(row) if n not in models]
        if new:
            store.update_rule(rule["id"], {"params": {**rule["params"], "models": [*models, *new]}})
            added.update(dict.fromkeys(new))
    return list(added)


def forget(row: dict) -> None:
    """Take a removed connection's models off the rule, so that a later connection
    with the same prefix is not approved by them."""
    from app.rules import store

    for rule in store.list_rules("agent"):
        models = rule["params"].get("models") if rule["type"] == "approved_models" else None
        kept = [m for m in models or [] if not m.startswith(f"{row['slug']}:")]
        # An empty list would approve every model: the last names stay.
        if kept and len(kept) != len(models):
            store.update_rule(rule["id"], {"params": {**rule["params"], "models": kept}})
