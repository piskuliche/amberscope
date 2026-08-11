"""Grouping a flat listing into run groups, and selecting out of it."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from amberscope.rerun.index import (
    FLOW_NAME_FROM_NODE_ID,
    FLOW_NAME_FROM_OVERRIDE,
    FLOW_NAME_FROM_SCRIPT,
    FLOW_NAME_PLACEHOLDER,
    PLACEHOLDER_FLOW_NAME,
    BackupObject,
    build_index,
    index_backup_url,
    list_backup_objects,
    summarize,
)
from amberscope.rerun.keys import ROLE_BULK, ROLE_ENDPOINT, ROLE_RESTART, UnknownBackupLayoutError

from tests.rerun._backup_harness import (
    BUCKET,
    FLOW_NAME,
    GROUP_NAME,
    PREFIX,
    SYSNAME,
    FakeS3Client,
    build_backup_tree,
)


def test_the_listing_carries_size_and_last_modified(s3_client: FakeS3Client) -> None:
    """The plan is costed from ``Size``, so a paginator that omits it is not enough."""
    objects = list_backup_objects(s3_client, BUCKET, PREFIX)
    assert objects
    assert all(obj.size > 0 for obj in objects)
    assert all(obj.last_modified is not None for obj in objects)
    assert objects == sorted(objects, key=lambda o: o.key)


def test_directory_markers_are_dropped_by_the_listing() -> None:
    """A zero-byte ``…/`` marker would otherwise become an object with no filename."""

    class _MarkerClient:
        def get_paginator(self, name: str) -> "_MarkerClient":
            del name
            return self

        def paginate(self, Bucket: str, Prefix: str):  # noqa: N803
            del Bucket, Prefix
            yield {
                "Contents": [
                    {"Key": f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/", "Size": 0},
                    {"Key": f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/complex.parm7.tar.zst", "Size": 5},
                ]
            }

    objects = list_backup_objects(_MarkerClient(), BUCKET, PREFIX)
    assert [obj.filename for obj in objects] == ["complex.parm7.tar.zst"]
    assert objects[0].last_modified is None


def test_index_groups_nodes_and_finds_the_script_object(s3_client: FakeS3Client) -> None:
    index = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}")
    assert len(index) == 1
    group = index.only_group()
    assert group.name == GROUP_NAME
    assert group.sysname == SYSNAME
    assert group.trials == [(0, "complex"), (1, "complex")]
    assert [script.filename for script in group.scripts] == [f"run-s3backup_{FLOW_NAME}-{GROUP_NAME}.py"]
    assert group.ignored == []


def test_every_node_directory_is_classified(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    roles = {(node.key.trial, node.key.role) for node in group.parsed_nodes if node.key}
    assert roles == {
        (0, ROLE_BULK),
        (0, ROLE_ENDPOINT),
        (0, ROLE_RESTART),
        (1, ROLE_BULK),
        (1, ROLE_ENDPOINT),
        (1, ROLE_RESTART),
    }


def test_url_for_reassembles_the_full_object_url(s3_client: FakeS3Client) -> None:
    index = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}")
    assert index.url_for("a/b.txt") == f"s3://{BUCKET}/a/b.txt"


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def test_select_filters_by_trial_leg_and_role(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    selected = group.select(trials=[1], roles=[ROLE_BULK])
    assert len(selected) == 1
    assert selected[0].key is not None
    assert selected[0].key.trial == 1 and selected[0].key.role == ROLE_BULK


def test_select_with_no_filters_returns_every_parsed_node(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    assert group.select() == group.select(trials=None, legs=None, roles=None)
    assert len(group.select()) == len(group.parsed_nodes)


def test_an_empty_filter_selects_nothing_rather_than_everything(s3_client: FakeS3Client) -> None:
    """``roles=()`` is a real restriction, not a synonym for ``roles=None``."""
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    assert group.select(roles=()) == []


def test_selection_matches_legs_verbatim() -> None:
    """``binder`` must not select ``binder_src`` -- CBFE runs both, separately."""
    keys = [
        f"{PREFIX}/{GROUP_NAME}/filterout_binder_src_trajs_backup_t0_cbfe-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/filterout_binder_dst_trajs_backup_t0_cbfe-{GROUP_NAME}/a.tar.zst",
    ]
    index = build_index([BackupObject(key, 1) for key in keys], bucket=BUCKET, prefix=PREFIX)
    group = index.only_group()
    assert group.select(legs=["binder"]) == []
    assert len(group.select(legs=["binder_src"])) == 1


def test_selection_is_sorted_deterministically(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    selected = group.select()
    assert [(n.key.trial, n.key.leg, n.key.role) for n in selected if n.key] == sorted(
        (n.key.trial, n.key.leg, n.key.role) for n in selected if n.key
    )


# ---------------------------------------------------------------------------
# Unknown layouts
# ---------------------------------------------------------------------------


def _index_with_a_mystery_node(strict: bool):
    keys = [
        f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/mystery_node-{GROUP_NAME}/b.tar.zst",
    ]
    return build_index(
        [BackupObject(key, 1) for key in keys],
        bucket=BUCKET,
        prefix=PREFIX,
        strict_layout=strict,
    )


def test_an_unknown_node_dir_raises_under_the_default_strict_layout() -> None:
    with pytest.raises(UnknownBackupLayoutError, match="mystery_node"):
        _index_with_a_mystery_node(strict=True)


def test_a_relaxed_index_warns_once_and_never_selects_the_unknown_node(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="amberscope.rerun.index"):
        index = _index_with_a_mystery_node(strict=False)
    assert sum("mystery_node" in record.message for record in caplog.records) == 1
    group = index.only_group()
    assert len(group.nodes) == 2
    assert len(group.parsed_nodes) == 1
    assert all(node.key is not None for node in group.select())


def test_the_uploaders_own_node_dirs_are_skipped_silently() -> None:
    keys = [
        f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/s3backup_abfeproduction-{GROUP_NAME}/b.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/s3results_abfeproduction-{GROUP_NAME}/c.tar.zst",
    ]
    group = build_index([BackupObject(k, 1) for k in keys], bucket=BUCKET, prefix=PREFIX).only_group()
    assert sorted(group.ignored) == ["s3backup_abfeproduction", "s3results_abfeproduction"]
    assert len(group.nodes) == 1


# ---------------------------------------------------------------------------
# Flow-name resolution
# ---------------------------------------------------------------------------


def test_flow_name_comes_from_the_script_for_convention_b(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    resolved = group.resolve_flow_name()
    assert (resolved.name, resolved.source) == (FLOW_NAME, FLOW_NAME_FROM_SCRIPT)
    assert not resolved.is_placeholder


def test_flow_name_comes_from_the_node_id_for_convention_a() -> None:
    key = f"{PREFIX}/{GROUP_NAME}/endpoint_complexfilter_t0_abfernaion-{GROUP_NAME}/a.nc"
    group = build_index([BackupObject(key, 1)], bucket=BUCKET, prefix=PREFIX).only_group()
    resolved = group.resolve_flow_name()
    assert (resolved.name, resolved.source) == ("abfernaion", FLOW_NAME_FROM_NODE_ID)


def test_an_override_beats_every_in_band_source(s3_client: FakeS3Client) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    resolved = group.resolve_flow_name("mine")
    assert (resolved.name, resolved.source) == ("mine", FLOW_NAME_FROM_OVERRIDE)


def test_a_missing_flow_name_falls_back_loudly(
    tmp_path: Path, source_files: Path, caplog: pytest.LogCaptureFixture
) -> None:
    build_backup_tree(tmp_path / "bucket", source_files, include_script=False)
    client = FakeS3Client(tmp_path / "bucket")
    group = index_backup_url(client, f"s3://{BUCKET}/{PREFIX}").only_group()
    with caplog.at_level(logging.WARNING, logger="amberscope.rerun.index"):
        resolved = group.resolve_flow_name()
    assert (resolved.name, resolved.source) == (PLACEHOLDER_FLOW_NAME, FLOW_NAME_PLACEHOLDER)
    assert resolved.is_placeholder
    assert any("placeholder" in record.message for record in caplog.records)


# ---------------------------------------------------------------------------
# Group access
# ---------------------------------------------------------------------------


def test_an_empty_listing_raises_file_not_found(tmp_path: Path) -> None:
    (tmp_path / "bucket").mkdir()
    with pytest.raises(FileNotFoundError):
        index_backup_url(FakeS3Client(tmp_path / "bucket"), f"s3://{BUCKET}/{PREFIX}")


def test_a_listing_with_no_run_group_raises_from_only_group() -> None:
    index = build_index([BackupObject(f"{PREFIX}/loose/file.txt", 1)], bucket=BUCKET, prefix=PREFIX)
    assert index.unmatched == [f"{PREFIX}/loose/file.txt"]
    with pytest.raises(FileNotFoundError, match="No backup run groups"):
        index.only_group()


def test_several_groups_must_be_disambiguated() -> None:
    keys = [
        f"{PREFIX}/jmc28-aaaa-2026-06-30/t0_complex-jmc28-aaaa-2026-06-30/a.tar.zst",
        f"{PREFIX}/jmc28-bbbb-2026-07-01/t0_complex-jmc28-bbbb-2026-07-01/a.tar.zst",
    ]
    index = build_index([BackupObject(k, 1) for k in keys], bucket=BUCKET, prefix=PREFIX)
    with pytest.raises(ValueError, match="2 run groups"):
        index.only_group()
    assert index.group_for("jmc28-bbbb-2026-07-01").sysname == "jmc28"
    with pytest.raises(KeyError, match="Available"):
        index.group_for("nope")


def test_summarize_lists_the_roles_per_trial(s3_client: FakeS3Client) -> None:
    index = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}")
    summary = summarize(index)
    assert summary[GROUP_NAME] == [
        "t0_complex (bulk, endpoint, restart)",
        "t1_complex (bulk, endpoint, restart)",
    ]
