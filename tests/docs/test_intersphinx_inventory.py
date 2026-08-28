"""The committed amberstudio inventory still resolves what the docs reference.

This is the guard for a deliberate blind spot.  Neither the user guide nor the dev
guide sets ``nitpicky = True``, so an **unresolved** py-domain reference degrades
silently to plain text: ``sphinx-build -W`` never sees it, and a stale
``objects.inv`` would quietly turn every ``{py:class}`~amberstudio...``` link into
an unstyled word without breaking any build.

So the inventory is checked directly.  If this fails, refresh it -- the procedure
is in ``docs/_inventories/README.md`` and in
``docs/admin/docs-pipeline.md``'s "The committed amberstudio inventory" section --
rather than deleting the sentinel.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

#: Repository root, two levels up from ``tests/docs/``.
REPO_ROOT = Path(__file__).resolve().parents[2]

INVENTORY = REPO_ROOT / "docs" / "_inventories" / "amberstudio-dev" / "objects.inv"

#: Symbols the amberscope guides reference by name.  The three production flows are
#: what the injection tutorials build; the three work nodes are what the injector
#: attaches to (``MDRun``/``LambdaMDRun``) and uploads through (``S3Backup``).
SENTINELS: tuple[str, ...] = (
    "amberstudio.flows.FlowABFEProduction",
    "amberstudio.flows.FlowCBFEProduction",
    "amberstudio.flows.FlowRBFEOptProduction",
    "amberstudio.worknodes.MDRun",
    "amberstudio.worknodes.LambdaMDRun",
    "amberstudio.worknodes.S3Backup",
)


def _load_python_domain() -> set[str]:
    """Return every object name the committed inventory declares in the py domain."""
    pytest.importorskip("sphinx")
    from sphinx.util.inventory import InventoryFile

    with INVENTORY.open("rb") as stream:
        inventory = InventoryFile.load(stream, "", lambda base, target: target)

    names: set[str] = set()
    for domain_and_role, entries in inventory.items():
        if domain_and_role.startswith("py:"):
            names.update(entries)
    return names


def test_the_inventory_is_committed() -> None:
    """It is a *committed* snapshot on purpose: no build environment can be assumed
    to reach amberstudio's docs, since both published sites are auth-gated."""
    assert INVENTORY.is_file(), f"missing committed inventory at {INVENTORY}"
    assert INVENTORY.stat().st_size > 0


@pytest.mark.parametrize("symbol", SENTINELS)
def test_the_referenced_amberstudio_symbols_still_resolve(symbol: str) -> None:
    names = _load_python_domain()
    assert symbol in names, (
        f"{symbol} is not in the committed inventory. Either amberstudio renamed it "
        f"(fix the docs) or the snapshot is stale (refresh it -- see "
        f"docs/_inventories/README.md)."
    )


def test_both_guides_that_reference_amberstudio_map_the_inventory() -> None:
    """The admin guide deliberately has no mapping; the other two must have one, and
    must point at this file by the srcdir-relative path that works from both."""
    relative = "../_inventories/amberstudio-dev/objects.inv"
    for guide in ("user", "dev"):
        conf = (REPO_ROOT / "docs" / guide / "conf.py").read_text(encoding="utf-8")
        assert "sphinx.ext.intersphinx" in conf, guide
        assert relative in conf, guide
        assert "AMBERSCOPE_AMBERSTUDIO_DOCS_URL" in conf, guide

    # Matched on the assignment, not the bare name: the admin conf.py's own docstring
    # explains where to copy the block from if that ever changes.  The docstring is
    # allowed to mention the extension, so only the code after it is scanned.
    admin = (REPO_ROOT / "docs" / "admin" / "conf.py").read_text(encoding="utf-8")
    assert "intersphinx_mapping = " not in admin
    first = ast.parse(admin).body[0]
    docstring_end = 0
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        docstring_end = first.end_lineno or 0
    code = "\n".join(admin.splitlines()[docstring_end:])
    assert "sphinx.ext.intersphinx" not in code
