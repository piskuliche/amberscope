"""The load-bearing test: a rerun publishes exactly what a live run would have.

The whole point of pinning ``sysname``, ``unique_hash`` and ``date_str`` -- and of
*reconstructing* rather than inventing the MD node ids -- is that a downstream reader
cannot tell a re-analysis from the live run it re-analyses.  That claim is only worth
anything if it is asserted, and asserting it must not require running any MD.

It does not.  ``inject_analysis`` builds every work node id from
``target_node.node.id``, and ``BaseS3Backup`` turns each uploading node's id into one
S3 key component.  So building both graphs -- a live ``FlowABFEProduction`` injection
and a ``ScopeRerunFlow`` over ``ScopeRerunSource`` nodes carrying the reconstructed
ids -- and comparing their node-id sets settles it at DAG-build time.

Nothing here touches the filesystem: ``ScopeRerunSource.__init__`` does not read
``trial_dir`` (only ``_run`` does), so the sources can point at paths that do not
exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import networkx as nx
import pytest

from amberstudio.flows import FlowABFEProduction, FlowRBFEOptProduction

from amberscope.flows.rerun import ScopeRerunFlow
from amberscope.injection import AnalysisSpec, InjectionResult, inject_analysis
from amberscope.injection.inject import dual_topology_ligands, inject_dual_topology_analysis
from amberscope.injection.selectors import production_trials
from amberscope.rerun.keys import md_node_id
from amberscope.worknodes.rerunsource import DEFAULT_STAGE, ScopeRerunSource
from amberscope.worknodes.s3analysis import ScopeRerunS3AnalysisBackup, ScopeS3AnalysisBackup

from tests._s3_fakes import filter_keys, keys_from_uploads
from tests._workspace_harness import require_prolif

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}
FLOW_NAME = "abfe"
RBFE_FLOW_NAME = "rbfeopt"
RBFE_END_TRIAL = 1
SYSNAME = "jmc28"
UNIQUE_HASH = "a1b2c3d4"
DATE = "2026-06-30"
END_TRIAL_COMPLEX = 2
END_TRIAL_BINDER = 2
STATES = ("first", "last")
_S3_URL = "s3://test-bucket/analysis"


class _FakeMover:
    """Records ``upload`` calls instead of touching S3."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, str]] = []

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        self.calls.append((local_path, remote_path))

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys``: what the recorded uploads put under the prefix."""
        del logger
        return filter_keys(keys_from_uploads(self.calls), remote_prefix)


# ---------------------------------------------------------------------------
# The two graphs
# ---------------------------------------------------------------------------


def _live_injection(spec: AnalysisSpec, **kwargs: Any) -> tuple[FlowABFEProduction, InjectionResult]:
    """Inject analysis into a real production flow, exactly as a live run does."""
    flow = FlowABFEProduction(
        name=FLOW_NAME,
        end_trial_complex=END_TRIAL_COMPLEX,
        end_trial_binder=END_TRIAL_BINDER,
        **ABFE_KWARGS,
    )
    result = inject_analysis(flow, spec, select=production_trials, states=STATES, **kwargs)
    return flow, result


def _live_trial_node_ids(flow: FlowABFEProduction) -> list[str]:
    """Return the production MD node ids the live flow actually built."""
    return sorted(node.id for node, _ in _live_targets(flow))


def _live_targets(flow: FlowABFEProduction) -> list[tuple[Any, str]]:
    """Return ``(node, env)`` for every production trial the live selector picks."""
    return [(target.node, target.env or "") for target in production_trials(flow.dag)]


def _rerun_sources(tmp_path: Path) -> list[ScopeRerunSource]:
    """Build one source per archived ``(trial, leg)``, with reconstructed ids.

    The ids come from :func:`~amberscope.rerun.keys.md_node_id`, which is the same
    function the runner uses -- so if the reconstruction drifts, this test fails
    rather than the production key set silently changing.
    """
    sources: list[ScopeRerunSource] = []
    for leg, end_trial in (("complex", END_TRIAL_COMPLEX), ("binder", END_TRIAL_BINDER)):
        for trial in range(1, end_trial + 1):
            sources.append(
                ScopeRerunSource(
                    md_node_id(trial, leg, FLOW_NAME),
                    trial_dir=tmp_path / "__trials__" / f"t{trial}_{leg}",
                    trial=trial,
                    leg=leg,
                    env=leg,
                    stage=DEFAULT_STAGE,
                    exchange=True,
                )
            )
    return sources


def _rerun_flow(tmp_path: Path, spec: AnalysisSpec, **kwargs: Any) -> ScopeRerunFlow:
    return ScopeRerunFlow(
        "scopererun_jmc28",
        sources=_rerun_sources(tmp_path),
        spec=spec,
        states=STATES,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# The S3 key grammar, reproduced from `BaseS3Backup`
# ---------------------------------------------------------------------------


def _backup_name(node_id: str, sysname: str, unique_hash: str, date_str: str) -> str:
    """Mirror ``BaseS3Backup._build_backup_name``, which is a plain f-string."""
    return f"{node_id}-{sysname}-{unique_hash}-{date_str}"


def test_the_local_grammar_helper_is_not_just_an_assumption() -> None:
    """The rest of this module compares two graphs through :func:`_backup_name`, a
    hand-written mirror of ``BaseS3Backup._build_backup_name``. If that mirror ever
    drifted from the real (static) method -- amberstudio reordering the f-string, say
    -- every equality assertion below would still pass, comparing two *wrong* key
    sets to each other. Anchoring it to the real implementation once is what makes
    the rest of the module's claims about actual S3 keys, not just about themselves.
    """
    from amberstudio.worknodes.s3backup import BaseS3Backup

    node_id = "scope_ligand_rmsd_t1_complex_abfe_first"
    # Note the real staticmethod's parameter order is (sysname, node_name, ...) --
    # the opposite of this module's `_backup_name(node_id, sysname, ...)`.
    assert _backup_name(node_id, SYSNAME, UNIQUE_HASH, DATE) == BaseS3Backup._build_backup_name(
        SYSNAME, node_id, UNIQUE_HASH, DATE
    )


def expected_group_entries(
    result: InjectionResult,
    sysname: str,
    unique_hash: str,
    date_str: str,
    *,
    script_object: Optional[str] = None,
) -> set[str]:
    """Return the S3 entries an uploader over ``result`` would create.

    One directory per node whose outputs reach the funnel, named
    ``<node_id>-<sysname>-<hash>-<date>``, all under
    ``<prefix>/<sysname>-<hash>-<date>/``. Plus, optionally, the bare captured-script
    object -- which is the one entry a rerun deliberately *does* differ on, since it
    records the source backup rather than a live invocation.
    """
    node_ids = {node.id for node in result.analysis_nodes}
    for node in (result.collector, result.reporter):
        if node is not None:
            node_ids.add(node.id)
    entries = {_backup_name(node_id, sysname, unique_hash, date_str) for node_id in node_ids}
    if script_object is not None:
        stem, _, suffix = script_object.rpartition(".")
        entries.add(f"{stem}-{_backup_name('scope_s3_analysis', sysname, unique_hash, date_str)}.{suffix}")
    return entries


# ---------------------------------------------------------------------------
# Equivalence
# ---------------------------------------------------------------------------


@pytest.fixture
def spec() -> AnalysisSpec:
    """A spec spanning both legs and both factory tiers, without needing ProLIF."""
    return AnalysisSpec.rmsd() | AnalysisSpec.rmsf()


def test_the_reconstructed_source_ids_equal_the_live_production_ids(tmp_path: Path, spec: AnalysisSpec) -> None:
    """The premise everything else rests on.

    All six production flows name the production trial ``f"t{trial}_{leg}_{name}"``;
    ``md_node_id`` reconstructs exactly that from ``(trial, leg)`` parsed out of the
    backup node directory plus the recovered flow name.
    """
    live_flow, _live = _live_injection(spec)
    rerun_ids = sorted(source.id for source in _rerun_sources(tmp_path))
    assert rerun_ids == _live_trial_node_ids(live_flow)


def test_the_analysis_node_id_sets_are_equal(tmp_path: Path, spec: AnalysisSpec) -> None:
    """The assertion the output-equivalence claim reduces to.

    ``inject_analysis`` builds every id as
    ``f"{wnid_prefix}_{factory}_{target_node.node.id}{window_suffix}"``, so equal
    target ids and an equal spec give equal analysis ids -- across both legs, both
    windows, and the environment gating that drops protein analyses on the binder leg.
    """
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)

    assert {node.id for node in rerun.analysis_nodes} == {node.id for node in live.analysis_nodes}
    assert rerun.analysis_nodes, "a spec that builds nothing would make this vacuous"


def test_the_slice_ids_are_equal_too(tmp_path: Path, spec: AnalysisSpec) -> None:
    """Slices do not upload, but their ids are the analysis nodes' suffixes."""
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)
    assert {node.id for node in rerun.slices} == {node.id for node in live.slices}


def test_there_is_exactly_one_collector_and_one_reporter_and_they_match(tmp_path: Path, spec: AnalysisSpec) -> None:
    """One pipeline per (run group x system) is what buys this.

    One pipeline per ``(group, leg, trial)`` would give one collector *each*, and with
    sysname/hash/date all pinned their
    ``scope_trial_collect-<sys>-<H>-<D>/scope-trial-summary_<sys>.csv.tar.zst`` objects
    are byte-identical keys -- so trial N would PUT over trial N-1 and the survivor
    would hold one trial's rows while looking complete. That is data loss, not a
    documentable difference.
    """
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)

    assert live.collector is not None and rerun.collector is not None
    assert live.reporter is not None and rerun.reporter is not None
    assert rerun.collector.id == live.collector.id == "scope_trial_collect"
    assert rerun.reporter.id == live.reporter.id == "scope_trial_report"


def test_the_published_group_entries_are_equal(tmp_path: Path, spec: AnalysisSpec) -> None:
    """The S3 key set itself, computed through the grammar ``BaseS3Backup`` uses."""
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)

    live_entries = expected_group_entries(live, SYSNAME, UNIQUE_HASH, DATE)
    rerun_entries = expected_group_entries(rerun.injection, SYSNAME, UNIQUE_HASH, DATE)
    assert rerun_entries == live_entries
    assert live_entries, "an empty key set would make this vacuous"
    # And the grammar really is the one the uploader uses.
    assert f"scope_trial_collect-{SYSNAME}-{UNIQUE_HASH}-{DATE}" in rerun_entries


def test_the_uploading_node_ids_helper_agrees_with_the_grammar(tmp_path: Path, spec: AnalysisSpec) -> None:
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)
    assert set(rerun.uploading_node_ids()) == {
        entry.rsplit(f"-{SYSNAME}-{UNIQUE_HASH}-{DATE}", 1)[0]
        for entry in expected_group_entries(live, SYSNAME, UNIQUE_HASH, DATE)
    }


def test_environment_gating_is_reproduced_leg_for_leg(tmp_path: Path) -> None:
    """A ligand-only ``binder`` leg must drop the protein analyses on both sides.

    If the rerun's ``env`` were unparsed (``None``), gating would silently not apply
    and the binder leg would get a ``ProteinRMSD`` that fails with
    ``Protein selection matched 0 atoms`` -- and the key sets would differ.
    """
    spec = AnalysisSpec.rmsd()
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)

    binder_live = {node.id for node in live.analysis_nodes if "_binder_" in node.id}
    binder_rerun = {node.id for node in rerun.analysis_nodes if "_binder_" in node.id}
    assert binder_rerun == binder_live
    assert not any("protein_rmsd" in node_id for node_id in binder_rerun)
    assert any("protein_rmsd" in node.id for node in live.analysis_nodes), "complex leg should keep it"


def test_the_provenance_keys_match(tmp_path: Path, spec: AnalysisSpec) -> None:
    """``ScopeTrialCollector`` is handed this mapping; a mismatch would re-key the CSV."""
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)
    assert set(rerun.injection.provenance) == set(live.provenance)


def test_the_trial_and_stage_columns_match(tmp_path: Path, spec: AnalysisSpec) -> None:
    """``SUMMARY_HEADER`` is ``env,trial,stage,lambda,metric,frame,time_ps,value``.

    Every one of those comes off the ``TargetNode``, so equal provenance values mean
    byte-identical CSV keys -- not merely equal filenames.
    """
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)
    for node_id, live_key in live.provenance.items():
        assert rerun.injection.provenance[node_id] == live_key


# ---------------------------------------------------------------------------
# The upload side
# ---------------------------------------------------------------------------


def test_the_rerun_publishes_through_the_pinned_leaf(tmp_path: Path, spec: AnalysisSpec) -> None:
    """Same funnel wnid, same fan-in, different concrete class."""
    _live_flow, live = _live_injection(spec, s3_analysis_url=_S3_URL, s3_mover=_FakeMover())
    rerun = _rerun_flow(
        tmp_path,
        spec,
        s3_analysis_url=_S3_URL,
        s3_mover=_FakeMover(),
        s3_analysis_kwargs={
            "node_cls": ScopeRerunS3AnalysisBackup,
            "unique_hash": UNIQUE_HASH,
            "date_str": DATE,
        },
    )

    assert live.s3_analysis_node is not None and rerun.s3_analysis_node is not None
    assert rerun.s3_analysis_node.id == live.s3_analysis_node.id == "scope_s3_analysis"
    assert type(live.s3_analysis_node) is ScopeS3AnalysisBackup
    assert type(rerun.s3_analysis_node) is ScopeRerunS3AnalysisBackup
    assert rerun.s3_analysis_node.unique_hash == UNIQUE_HASH
    assert rerun.s3_analysis_node._current_date_str() == DATE

    live_parents = {node.id for node in _live_flow.dag.predecessors(live.s3_analysis_node)}
    rerun_parents = {node.id for node in rerun.dag.predecessors(rerun.s3_analysis_node)}
    assert rerun_parents == live_parents


def test_the_full_default_spec_also_matches(tmp_path: Path) -> None:
    """The spec a real run uses, contacts and derived nodes included."""
    require_prolif()
    spec = AnalysisSpec.default()
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec)
    assert {node.id for node in rerun.analysis_nodes} == {node.id for node in live.analysis_nodes}
    assert expected_group_entries(rerun.injection, SYSNAME, UNIQUE_HASH, DATE) == expected_group_entries(
        live, SYSNAME, UNIQUE_HASH, DATE
    )


def test_a_wnid_prefix_mismatch_is_what_breaks_equivalence(tmp_path: Path, spec: AnalysisSpec) -> None:
    """A negative control, so the equality assertions above are not vacuous."""
    _live_flow, live = _live_injection(spec)
    rerun = _rerun_flow(tmp_path, spec, wnid_prefix="other")
    assert {node.id for node in rerun.analysis_nodes} != {node.id for node in live.analysis_nodes}


# ---------------------------------------------------------------------------
# RBFE arm -- dual-topology ligand scoping (ATTMOS/amberscope#28)
# ---------------------------------------------------------------------------
#
# RBFE is uniform: both `complex` and `binder` legs are dual-topology, unlike
# CBFE's mixed `binder_src`/`binder_dst`. So the same leg names and the same
# `md_node_id` reconstruction the ABFE arm above already validates apply here
# unchanged; the only new thing under test is `ligands`.


def _rbfe_live_injection(**kwargs: Any) -> tuple[FlowRBFEOptProduction, InjectionResult]:
    """Inject the dual-topology analysis into a real RBFE production flow."""
    flow = FlowRBFEOptProduction(
        name=RBFE_FLOW_NAME,
        end_trial_complex=RBFE_END_TRIAL,
        end_trial_binder=RBFE_END_TRIAL,
        **ABFE_KWARGS,
    )
    result = inject_dual_topology_analysis(
        flow, spec=AnalysisSpec.ligand_rmsd(), select=production_trials, states=STATES, **kwargs
    )
    return flow, result


def _rbfe_rerun_sources(tmp_path: Path) -> list[ScopeRerunSource]:
    """One source per ``(trial, leg)``, both legs dual-topology (uniform RBFE)."""
    sources: list[ScopeRerunSource] = []
    for leg in ("complex", "binder"):
        for trial in range(1, RBFE_END_TRIAL + 1):
            sources.append(
                ScopeRerunSource(
                    md_node_id(trial, leg, RBFE_FLOW_NAME),
                    trial_dir=tmp_path / "__trials__" / f"t{trial}_{leg}",
                    trial=trial,
                    leg=leg,
                    env=leg,
                    stage=DEFAULT_STAGE,
                    exchange=True,
                )
            )
    return sources


def _rbfe_rerun_flow(tmp_path: Path, **kwargs: Any) -> ScopeRerunFlow:
    return ScopeRerunFlow(
        "scopererun_rbfe",
        sources=_rbfe_rerun_sources(tmp_path),
        spec=AnalysisSpec.ligand_rmsd(),
        states=STATES,
        **kwargs,
    )


def test_the_rbfe_dual_topology_analysis_node_id_sets_are_equal(tmp_path: Path) -> None:
    """The RBFE counterpart of ``test_the_analysis_node_id_sets_are_equal``: a live
    ``inject_dual_topology_analysis`` over ``FlowRBFEOptProduction`` and a
    ``ScopeRerunFlow(ligands=dual_topology_ligands())`` over the reconstructed
    sources must build the identical analysis-node-id set."""
    live_flow, live = _rbfe_live_injection()
    rerun = _rbfe_rerun_flow(tmp_path, ligands=dual_topology_ligands())

    live_ids = {node.id for node in live.analysis_nodes}
    rerun_ids = {node.id for node in rerun.analysis_nodes}
    assert rerun_ids == live_ids
    assert live_ids, "an empty node set would make this vacuous"
    assert nx.is_directed_acyclic_graph(live_flow.dag)
    assert any(node_id.endswith("_lig1") for node_id in live_ids)
    assert any(node_id.endswith("_lig2") for node_id in live_ids)


def test_a_rerun_with_ligands_does_not_equal_a_live_injection_without_them(tmp_path: Path) -> None:
    """The negative that makes the positive above non-vacuous (L8): a ligand label
    changes *every* per-ligand node id, so a rerun that correctly carries
    ``dual_topology_ligands()`` must NOT collide with the same live RBFE flow's
    injection when it is given no ligands at all and pools into one unlabeled
    series -- if it did, labels would not actually be reaching the node ids."""
    live_pooled_flow = FlowRBFEOptProduction(
        name=RBFE_FLOW_NAME, end_trial_complex=RBFE_END_TRIAL, end_trial_binder=RBFE_END_TRIAL, **ABFE_KWARGS
    )
    live_pooled = inject_analysis(live_pooled_flow, AnalysisSpec.ligand_rmsd(), select=production_trials, states=STATES)

    rerun = _rbfe_rerun_flow(tmp_path, ligands=dual_topology_ligands())

    pooled_ids = {node.id for node in live_pooled.analysis_nodes}
    rerun_ids = {node.id for node in rerun.analysis_nodes}
    assert pooled_ids, "an empty pooled set would make this vacuous"
    assert rerun_ids != pooled_ids
    assert not (rerun_ids & pooled_ids), "labeled and unlabeled ids must not even overlap"
