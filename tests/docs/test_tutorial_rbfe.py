"""Guard for ``docs/user/tutorials/inject-rbfe.md``.

The dual-topology page: both transforming ligands live in one trajectory, so every
ligand-scoped analysis runs twice.  The page's snippets and node-id lists are
pinned here.  The page footer names this module.

Mirrors ``tests/injection/test_inject.py``'s dual-topology cases; nothing is launched.
"""

from __future__ import annotations

import networkx as nx

from amberstudio.flows import FlowRBFEOptProduction

from amberscope.injection import LigandTarget, inject_dual_topology_analysis
from amberscope.injection.inject import (
    DUAL_TOPOLOGY_LIGAND1,
    DUAL_TOPOLOGY_LIGAND2,
    dual_topology_ligands,
)

from tests._workspace_harness import require_plotly, require_prolif


def _flow(name: str = "rbfeopt") -> FlowRBFEOptProduction:
    """The page's flow, verbatim: one complex and one binder production trial."""
    return FlowRBFEOptProduction(
        name=name,
        end_trial_complex=1,
        end_trial_binder=1,
        heating_restraint_mask=":1-10",
    )


def test_the_tutorial_snippet_builds_the_quoted_graph() -> None:
    """The counts the page prints."""
    require_prolif()
    require_plotly()
    flow = _flow()

    result = inject_dual_topology_analysis(flow, states=("last",))

    assert nx.is_directed_acyclic_graph(flow.dag)
    assert len(result.targets) == 2  # one complex, one binder
    assert len(result.slices) == 2  # one window each
    assert len(result.analysis_nodes) == 19
    assert len(result.created_nodes) == 23  # 2 slices + 19 + collector + reporter


def test_ligand_scoped_factories_run_twice_and_shared_ones_once() -> None:
    """The page's central point.  ``protein_rmsd`` has no ligand in it, so one node
    covers both; everything ligand-scoped is built once per ``LigandTarget``, off the
    **same** slice."""
    require_prolif()
    require_plotly()
    flow = _flow()

    result = inject_dual_topology_analysis(flow, states=("last",))
    ids = sorted(node.id for node in result.analysis_nodes)

    assert ids == [
        "scope_binding_site_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_binding_site_rmsd_t1_complex_rbfeopt_last_lig2",
        "scope_contact_barcode_t1_complex_rbfeopt_last_lig1",
        "scope_contact_barcode_t1_complex_rbfeopt_last_lig2",
        "scope_contact_frequency_t1_complex_rbfeopt_last_lig1",
        "scope_contact_frequency_t1_complex_rbfeopt_last_lig2",
        "scope_contacts_t1_complex_rbfeopt_last_lig1",
        "scope_contacts_t1_complex_rbfeopt_last_lig2",
        "scope_hbonds_t1_complex_rbfeopt_last_lig1",
        "scope_hbonds_t1_complex_rbfeopt_last_lig2",
        "scope_ligand_pose_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_ligand_pose_rmsd_t1_complex_rbfeopt_last_lig2",
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig2",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2",
        "scope_protein_rmsd_t1_complex_rbfeopt_last",
        "scope_report_t1_complex_rbfeopt_last_lig1",
        "scope_report_t1_complex_rbfeopt_last_lig2",
    ]

    # Exactly one unlabeled node: the shared protein RMSD.
    unlabeled = [i for i in ids if not i.endswith(("_lig1", "_lig2"))]
    assert unlabeled == ["scope_protein_rmsd_t1_complex_rbfeopt_last"]

    # Both ligands hang off one shared slice per (target, window), not two.
    assert len(result.slices) == 2


def test_the_defaults_are_mdanalysis_resnames_not_amber_masks() -> None:
    """The page's warning box, asserted in both directions.

    ``FlowRBFEOptProduction`` places its two transforming ligands at the *Amber*
    masks ``:1``/``:2``, but these work nodes select through MDAnalysis.  Passing the
    mask matches zero atoms -- at **run** time, long after the injection looked fine.
    """
    require_prolif()
    require_plotly()

    ligand1, ligand2 = dual_topology_ligands()
    assert (ligand1.selection, ligand2.selection) == ("resname L01", "resname L02")
    assert (DUAL_TOPOLOGY_LIGAND1, DUAL_TOPOLOGY_LIGAND2) == ("resname L01", "resname L02")
    assert (ligand1.label, ligand2.label) == ("lig1", "lig2")

    flow = _flow()
    result = inject_dual_topology_analysis(flow, states=("last",))
    rmsd = [n for n in result.analysis_nodes if n.id.startswith("scope_ligand_rmsd_")]
    selections = {node.selection for node in rmsd}

    assert selections == {"(resname L01) and not name H*", "(resname L02) and not name H*"}
    assert not any(token in selection for selection in selections for token in (":1", ":2", "resid"))


def test_custom_ligand_targets_replace_the_defaults() -> None:
    """The page's "your topology names them differently" escape hatch."""
    require_prolif()
    require_plotly()
    flow = _flow()

    result = inject_dual_topology_analysis(
        flow,
        ligand1="resname MOL",
        ligand2="resname LIG",
        labels=("src", "dst"),
        states=("last",),
    )
    ids = sorted(n.id for n in result.analysis_nodes if n.id.startswith("scope_ligand_rmsd_"))
    assert all(i.endswith(("_src", "_dst")) for i in ids), ids

    rmsd = [n for n in result.analysis_nodes if n.id.startswith("scope_ligand_rmsd_")]
    assert {node.selection for node in rmsd} == {"(resname MOL) and not name H*", "(resname LIG) and not name H*"}


def test_a_ligand_target_validates_its_own_label() -> None:
    """A label becomes part of every node id and every S3 key, so it is checked at
    construction rather than at upload."""
    target = LigandTarget(label="lig1", selection="resname L01")
    assert target.selection == "resname L01"
    assert target.binding_site_selection is None
    assert target.binding_site_for() == "(byres (protein and around 5 (resname L01))) and not name H*"
