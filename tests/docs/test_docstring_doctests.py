"""Run the curated docstring doctests.

Only an explicit list of modules, never a whole-package sweep: most examples in
this package need a topology, a trajectory or a live scheduler and are therefore
marked ``# doctest: +SKIP`` -- which stays skipped here, exactly as it does in a
rendered doc page.  What runs is the subset that is genuinely self-contained, so
that a docstring example which stops being true fails a test instead of quietly
misleading a reader.

Adding a runnable ``Examples`` block to a module?  Add the module here.  No
``pytest.ini`` change is involved: this is an ordinary test module.
"""

from __future__ import annotations

import doctest
import importlib

import pytest

#: Modules whose docstring examples are executed.
DOCTEST_MODULES: tuple[str, ...] = (
    "amberscope.injection.legs",
    "amberscope.injection.selectors",
    "amberscope.injection.spec",
    "amberscope.rerun.keys",
    "amberscope.worknodes.analysis.bridges",
    "amberscope.worknodes.analysis.contactsummary",
    "amberscope.worknodes.analysis.dihedrals",
    "amberscope.worknodes.analysis.prolifcontacts",
    "amberscope.worknodes.stateslice",
    "amberscope.worknodes.watpocket",
)


@pytest.mark.parametrize("module_name", DOCTEST_MODULES)
def test_docstring_examples_still_hold(module_name: str) -> None:
    module = importlib.import_module(module_name)
    results = doctest.testmod(module, verbose=False, report=True)
    assert results.failed == 0, f"{results.failed} doctest failure(s) in {module_name}"


def test_the_curated_list_is_sorted_and_unique() -> None:
    """Kept mechanical so a new entry lands in an obvious place."""
    assert list(DOCTEST_MODULES) == sorted(set(DOCTEST_MODULES))
