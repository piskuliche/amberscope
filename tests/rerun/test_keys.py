"""The S3 key grammar: both node-id conventions, and the traps in each."""

from __future__ import annotations

import pytest

from amberscope.rerun.keys import (
    CONVENTION_A,
    CONVENTION_B,
    ROLE_BULK,
    ROLE_ENDPOINT,
    ROLE_RESTART,
    UnknownBackupLayoutError,
    env_for_leg,
    is_ignored_node_id,
    looks_like_backup_tree,
    md_node_id,
    parse_node_dir,
    parse_node_id,
    parse_run_group,
    recover_flow_name,
    strip_group_suffix,
    unknown_layout_error,
)

# ---------------------------------------------------------------------------
# Run groups
# ---------------------------------------------------------------------------


def test_run_group_parses_the_three_components() -> None:
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    assert (group.sysname, group.unique_hash, group.date_str) == ("jmc28", "a1b2c3d4", "2026-06-30")
    assert group.name == "jmc28-a1b2c3d4-2026-06-30"


def test_a_sysname_containing_dashes_survives_the_greedy_parse() -> None:
    """The date contains dashes, so the tail is anchored and the head is greedy."""
    group = parse_run_group("my-weird-sys-2-deadbeef-2026-01-02")
    assert group is not None
    assert group.sysname == "my-weird-sys-2"
    assert group.unique_hash == "deadbeef"


def test_the_hash_is_not_assumed_to_be_eight_hex_characters() -> None:
    """``BaseS3Backup.__init__`` accepts a caller-supplied ``unique_hash``.

    Pinning it to ``[0-9a-f]{8}`` would make every rerun-published group -- whose
    hash is pinned from outside -- unparsable by the next reader.
    """
    group = parse_run_group("jmc28-7-2026-06-30")
    assert group is not None and group.unique_hash == "7"
    group = parse_run_group("jmc28-RERUN0001-2026-06-30")
    assert group is not None and group.unique_hash == "RERUN0001"


def test_a_non_group_name_returns_none() -> None:
    assert parse_run_group("jmc28-a1b2c3d4") is None
    assert parse_run_group("jmc28-a1b2c3d4-2026-6-30") is None


def test_edge_sysnames_use_the_edge_separator_and_still_parse() -> None:
    group = parse_run_group("lig1~lig2-a1b2c3d4-2026-06-30")
    assert group is not None and group.sysname == "lig1~lig2"


# ---------------------------------------------------------------------------
# Stripping the group suffix off a node directory
# ---------------------------------------------------------------------------


def test_the_group_suffix_is_stripped_as_a_literal() -> None:
    group = parse_run_group("my-sys-a1b2c3d4-2026-06-30")
    assert group is not None
    assert strip_group_suffix("t1_complex-my-sys-a1b2c3d4-2026-06-30", group) == "t1_complex"


def test_a_node_dir_from_another_group_is_rejected() -> None:
    group = parse_run_group("my-sys-a1b2c3d4-2026-06-30")
    assert group is not None
    assert strip_group_suffix("t1_complex-other-a1b2c3d4-2026-06-30", group) is None


# ---------------------------------------------------------------------------
# Convention B -- abfe/rbfe/abfeopt/rbfeopt production
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("node_id", "trial", "leg", "role"),
    [
        ("t0_complex", 0, "complex", ROLE_BULK),
        ("t12_binder", 12, "binder", ROLE_BULK),
        ("t1_complex_trajs", 1, "complex", ROLE_ENDPOINT),
        ("t1_binder_trajs", 1, "binder", ROLE_ENDPOINT),
        ("t3_complex_equil2_rst7", 3, "complex", ROLE_RESTART),
        ("t3_binder_shifted_rst7", 3, "binder", ROLE_RESTART),
    ],
)
def test_convention_b_node_ids(node_id: str, trial: int, leg: str, role: str) -> None:
    key = parse_node_id(node_id)
    assert key is not None
    assert (key.trial, key.leg, key.role, key.convention) == (trial, leg, role, CONVENTION_B)
    assert key.flow_name is None


# ---------------------------------------------------------------------------
# Convention A -- abfernaion, cbfeproduction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("node_id", "trial", "leg", "role", "flow"),
    [
        ("filterout_complex_trajs_backup_t0_abfernaion", 0, "complex", ROLE_BULK, "abfernaion"),
        ("filter_complex_rst7_backup_t2_abfernaion", 2, "complex", ROLE_RESTART, "abfernaion"),
        ("endpoint_complexfilter_t2_abfernaion", 2, "complex", ROLE_ENDPOINT, "abfernaion"),
        ("filterout_binder_src_trajs_backup_t1_cbfe", 1, "binder_src", ROLE_BULK, "cbfe"),
        ("filter_binder_dst_rst7_backup_t1_cbfe", 1, "binder_dst", ROLE_RESTART, "cbfe"),
        (
            "filter_binder_src_shifted_rst7_backup_t1_cbfeoptproduction",
            1,
            "binder_src",
            ROLE_RESTART,
            "cbfeoptproduction",
        ),
        (
            "filter_complex_shifted_rst7_backup_t1_cbfeoptproduction",
            1,
            "complex",
            ROLE_RESTART,
            "cbfeoptproduction",
        ),
    ],
)
def test_convention_a_node_ids(node_id: str, trial: int, leg: str, role: str, flow: str) -> None:
    key = parse_node_id(node_id)
    assert key is not None
    assert (key.trial, key.leg, key.role, key.convention, key.flow_name) == (
        trial,
        leg,
        role,
        CONVENTION_A,
        flow,
    )


def test_endpoint_binder_src_has_no_underscore_before_filter() -> None:
    """``cbfeproduction.py:517`` builds ``endpoint_{leg}filter_t{n}_{name}``.

    A ``\\w+`` leg class swallows the ``filter`` token and mis-parses the leg, which
    is why legs are enumerated. This is the single most breakable line in the module.
    """
    key = parse_node_id("endpoint_binder_srcfilter_t2_cbfe")
    assert key is not None
    assert key.leg == "binder_src"
    assert key.role == ROLE_ENDPOINT
    assert key.trial == 2
    assert key.flow_name == "cbfe"


def test_a_flow_name_containing_dashes_is_kept_whole() -> None:
    key = parse_node_id("endpoint_complexfilter_t0_my-cbfe-run")
    assert key is not None and key.flow_name == "my-cbfe-run"


def test_binder_src_and_dst_collapse_to_the_binder_environment() -> None:
    """``ENV_CAPABILITIES`` has no ``binder_src`` key, and an unknown env means *no*
    gating -- which would build a protein RMSD on a ligand-in-water box."""
    assert env_for_leg("binder_src") == "binder"
    assert env_for_leg("binder_dst") == "binder"
    assert env_for_leg("binder") == "binder"
    assert env_for_leg("complex") == "complex"


def test_the_leg_is_kept_verbatim_on_the_key() -> None:
    key = parse_node_id("filterout_binder_dst_trajs_backup_t1_cbfe")
    assert key is not None
    assert key.leg == "binder_dst"
    assert key.trial_dirname == "t1_binder_dst"
    assert key.trial_key == (1, "binder_dst")


# ---------------------------------------------------------------------------
# Ignored and unknown ids
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("node_id", ["s3backup_abfeproduction", "s3results_cbfe"])
def test_uploader_own_node_ids_are_known_ignored(node_id: str) -> None:
    assert is_ignored_node_id(node_id)
    assert parse_node_id(node_id) is None


@pytest.mark.parametrize("node_id", ["t1_target", "mystery_node", "endpoint_targetfilter_t0_x"])
def test_unrecognized_node_ids_return_none(node_id: str) -> None:
    assert parse_node_id(node_id) is None
    assert not is_ignored_node_id(node_id)


def test_the_unknown_layout_error_names_the_offenders_and_both_conventions() -> None:
    error = unknown_layout_error(["mystery-jmc28-a1b2c3d4-2026-06-30"], group_name="jmc28-a1b2c3d4-2026-06-30")
    assert isinstance(error, UnknownBackupLayoutError)
    message = str(error)
    assert "mystery-jmc28-a1b2c3d4-2026-06-30" in message
    assert "endpoint_" in message and "filterout_" in message
    assert "strict_layout=False" in message


# ---------------------------------------------------------------------------
# Node directories
# ---------------------------------------------------------------------------


def test_parse_node_dir_combines_the_two_steps() -> None:
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    key = parse_node_dir("t1_complex_trajs-jmc28-a1b2c3d4-2026-06-30", group)
    assert key is not None and key.role == ROLE_ENDPOINT and key.trial == 1


# ---------------------------------------------------------------------------
# Flow-name recovery from the captured script object
# ---------------------------------------------------------------------------


def test_flow_name_is_recovered_from_the_bare_script_object() -> None:
    """Convention B carries no flow name, so the script object is the only source."""
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    assert recover_flow_name("run-s3backup_abfeproduction-jmc28-a1b2c3d4-2026-06-30.py", group) == "abfeproduction"


def test_flow_name_recovery_uses_the_last_marker() -> None:
    """A script whose own stem contains ``-s3backup_`` must not win over the node id."""
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    name = "my-s3backup_helper-s3backup_rbfeproduction-jmc28-a1b2c3d4-2026-06-30.py"
    assert recover_flow_name(name, group) == "rbfeproduction"


def test_flow_name_recovery_handles_a_dashed_flow_name() -> None:
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    assert recover_flow_name("run-s3backup_my-flow-jmc28-a1b2c3d4-2026-06-30.py", group) == "my-flow"


def test_flow_name_recovery_handles_a_dashed_sysname() -> None:
    group = parse_run_group("my-sys-a1b2c3d4-2026-06-30")
    assert group is not None
    assert recover_flow_name("run-s3backup_abfe-my-sys-a1b2c3d4-2026-06-30.py", group) == "abfe"


@pytest.mark.parametrize(
    "name",
    ["unrelated.txt", "no-extension", "run-something-else-jmc28-a1b2c3d4-2026-06-30.py"],
)
def test_flow_name_recovery_returns_none_for_a_non_script_object(name: str) -> None:
    group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    assert group is not None
    assert recover_flow_name(name, group) is None


# ---------------------------------------------------------------------------
# MD node id reconstruction
# ---------------------------------------------------------------------------


def test_md_node_ids_match_what_the_production_flows_build() -> None:
    """All six flows name the production trial ``f"t{trial}_{leg}_{name}"``."""
    assert md_node_id(1, "complex", "abfeproduction") == "t1_complex_abfeproduction"
    assert md_node_id(0, "binder_src", "cbfe") == "t0_binder_src_cbfe"


# ---------------------------------------------------------------------------
# Legacy fingerprint
# ---------------------------------------------------------------------------


def test_modern_keys_are_recognized_as_a_backup_tree() -> None:
    keys = [
        "backup/jmc28-a1b2c3d4-2026-06-30/t1_complex-jmc28-a1b2c3d4-2026-06-30/complex.parm7.tar.zst",
        "backup/jmc28-a1b2c3d4-2026-06-30/run-s3backup_abfe-jmc28-a1b2c3d4-2026-06-30.py",
    ]
    assert looks_like_backup_tree(keys, "backup")


def test_a_legacy_flat_archive_does_not_false_positive() -> None:
    """The old runners built one top-level ``.tar``/``.tar.zst`` per trial."""
    assert not looks_like_backup_tree(["backup/jmc28_t1_complex.tar.zst"], "backup")
    assert not looks_like_backup_tree(["backup/foo.v2.tar.zst"], "backup")


def test_a_nested_but_non_group_shaped_tree_does_not_false_positive() -> None:
    assert not looks_like_backup_tree(["backup/run1/trial1/complex.nc"], "backup")


def test_the_fingerprint_tolerates_a_missing_or_slashed_prefix() -> None:
    keys = ["jmc28-a1b2c3d4-2026-06-30/t1_complex-jmc28-a1b2c3d4-2026-06-30/x.nc"]
    assert looks_like_backup_tree(keys, "")
    assert looks_like_backup_tree(["p/" + keys[0]], "/p/")
