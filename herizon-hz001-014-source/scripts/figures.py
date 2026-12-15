"""Read a published figure from the receipt that measured it.

SPEC 531. Five times this session a number was typed into rendered prose beside
the receipt that holds it -- §499.1, §500.1, §501.1, §520.1, §524.1 -- and every
one was written INSIDE A CORRECTION, because that is the moment the number is
freshest in hand and the rows feel redundant.

The existing defence is a ratchet that counts typed figures and refuses to let
the count rise. It works, and it works AFTERWARDS: the figure is written, the
audit goes red, the author goes back. That has caught all five and prevented
none of them.

This is the other half. `fig()` makes the source the required argument, so a
number cannot be written without saying where it came from, and a receipt that
changes moves the prose with it.

    fig("results/footprint_audit.json", "models", key="moe-30b-a3b",
        field="gap_mib", fmt="{:,} MiB")
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class MissingFigure(KeyError):
    """The receipt does not carry the value asked for.

    Deliberately an EXCEPTION and not a fallback string. A renderer that cannot
    find its number should fail where a reader will see it, rather than emit a
    dash that reads as "measured, and it was nothing" -- SPEC 498's lesson about
    a receipt asserting what it did not measure.
    """


def load(rel: str) -> dict | list:
    p = ROOT / rel
    if not p.exists():
        raise MissingFigure(f"{rel} does not exist")
    return json.loads(p.read_text())


def fig(rel: str, *path: str, key: str | None = None, field: str | None = None,
        fmt: str = "{}", default: object = ...) -> str:
    """One formatted figure, read from `rel`.

    `path` walks nested dicts. `key`/`field` select a row out of a list of dicts
    by its `key` value -- the shape every receipt in this repo uses for per-model
    and per-arm rows. `default` is returned formatted when the value is absent;
    omit it to raise, which is the right behaviour for a figure the prose asserts.
    """
    node: object = load(rel)
    for p in path:
        if not isinstance(node, dict) or p not in node:
            if default is not ...:
                return fmt.format(default)
            raise MissingFigure(f"{rel}: no '{p}'")
        node = node[p]
    if key is not None:
        rows = node if isinstance(node, list) else []
        node = next((r for r in rows if isinstance(r, dict) and r.get("key") == key), None)
        if node is None:
            if default is not ...:
                return fmt.format(default)
            raise MissingFigure(f"{rel}: no row keyed '{key}'")
    if field is not None:
        if not isinstance(node, dict) or field not in node:
            if default is not ...:
                return fmt.format(default)
            raise MissingFigure(f"{rel}: row '{key}' has no '{field}'")
        node = node[field]
    return fmt.format(node)
