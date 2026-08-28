"""Every ``__all__`` name in the package's public barrels resolves.

WP3 of ``amberscope_plans/docs-cleanup-tutorials-26-08-28.md`` extended
``__all__`` in ``amberscope.injection``, ``amberscope.injection.inject`` and
rebuilt ``amberscope.worknodes.__all__`` as the union of its submodules'
``__all__``\\ s.  A name that is exported but not actually importable off the
barrel breaks ``from amberscope.worknodes import <name>`` and the automodapi
page that walks ``__all__`` to build the dev-guide API reference -- and would
not be caught by ``ruff``/``mypy``, since both check *usage*, not that a
declared export exists.

This mirrors ``tests/docs/test_tutorial_rem.py``'s
``getattr(artifacts, name) for name in artifacts.__all__`` pattern, generalized
to every public barrel and to ``import *`` itself.

Nothing is launched; only import-time attribute resolution is checked.
"""

from __future__ import annotations

import importlib

import pytest

#: Barrels whose ``__all__`` this test resolves against their own module
#: namespace.  ``amberscope.flows`` has no ``rerun``/``cli`` counterpart in
#: this list on purpose -- ``rerun/__init__.py`` and ``cli/__init__.py`` both
#: declare ``__all__ = ()`` deliberately (WP3.4: they document nothing at the
#: barrel level, only through their submodules).
BARREL_MODULES: tuple[str, ...] = (
    "amberscope.injection",
    "amberscope.worknodes",
    "amberscope.artifacts",
    "amberscope.flows",
)


@pytest.mark.parametrize("module_name", BARREL_MODULES)
def test_every_all_name_is_an_attribute_of_the_barrel(module_name: str) -> None:
    module = importlib.import_module(module_name)
    assert module.__all__, f"{module_name}.__all__ is empty"
    missing = [name for name in module.__all__ if not hasattr(module, name)]
    assert missing == [], f"{module_name}.__all__ names not resolvable: {missing}"


@pytest.mark.parametrize("module_name", BARREL_MODULES)
def test_all_has_no_duplicates(module_name: str) -> None:
    """Unlike ``test_docstring_doctests.py``'s flat, alphabetized
    ``DOCTEST_MODULES`` tuple, these barrels group names by submodule rather
    than sort them -- so only uniqueness is mechanical here, not order."""
    module = importlib.import_module(module_name)
    names = list(module.__all__)
    assert len(names) == len(set(names)), module_name


@pytest.mark.parametrize("module_name", BARREL_MODULES)
def test_star_import_surface_matches_all(module_name: str) -> None:
    """``from <module> import *`` must bind exactly the names ``__all__``
    promises -- neither fewer (an export that silently fails to bind) nor
    more (an unlisted public name leaking through)."""
    namespace: dict[str, object] = {}
    exec(f"from {module_name} import *", namespace)  # noqa: S102
    namespace.pop("__builtins__", None)
    module = importlib.import_module(module_name)
    assert set(namespace) == set(module.__all__)


@pytest.mark.parametrize(
    "leaf_module",
    (
        "amberscope.injection.legs",
        "amberscope.injection.selectors",
        "amberscope.injection.spec",
        "amberscope.injection.inject",
    ),
)
def test_injection_barrel_reexports_every_submodule_all(leaf_module: str) -> None:
    """WP3.1/WP3.2: ``amberscope.injection`` re-exports ``.legs`` in full
    (``ENV_BY_LEG``, ``KNOWN_LEGS``, ``SINGLE_LIGAND_LEGS``,
    ``check_leg_ligand_scope``, ``env_for_leg``, ``ligands_for_leg``), adds
    ``parse_trial_leg`` from ``.selectors``, and ``inject.py`` exports the
    ``DUAL_TOPOLOGY_LIGAND1``/``DUAL_TOPOLOGY_LIGAND2`` pair it was missing."""
    barrel = importlib.import_module("amberscope.injection")
    leaf = importlib.import_module(leaf_module)
    missing = [name for name in getattr(leaf, "__all__", ()) if name not in barrel.__all__]
    assert missing == [], f"{leaf_module}.__all__ names not re-exported by amberscope.injection: {missing}"


def test_worknodes_all_is_the_union_of_its_submodules_all() -> None:
    """WP3.3: ``worknodes/__init__.py`` rebuilds its ``__all__`` mechanically
    as the union of every submodule's own ``__all__`` -- the same pattern
    ``artifacts/__init__.py`` already used via ``_analysis_all``.  This closes
    every gap by construction, so the test checks the construction invariant
    rather than an enumerated name list that would drift again."""
    import amberscope.worknodes as worknodes_barrel

    submodules = (
        "amberscope.worknodes.stateslice",
        "amberscope.worknodes.rerunsource",
        "amberscope.worknodes.s3analysis",
        "amberscope.worknodes.rem",
        "amberscope.worknodes.trialcollect",
        "amberscope.worknodes.trialreport",
        "amberscope.worknodes.watpocket",
    )
    barrel_all = set(worknodes_barrel.__all__)
    for name in submodules:
        submodule = importlib.import_module(name)
        submodule_all = set(getattr(submodule, "__all__", ()))
        missing = submodule_all - barrel_all
        assert not missing, f"{name}.__all__ names missing from amberscope.worknodes: {sorted(missing)}"
