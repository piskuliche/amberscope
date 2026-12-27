"""Re-analysis of a finished run whose files are already on local disk.

:func:`local_rerun_pipeline` is the no-S3 counterpart of
:class:`~amberscope.rerun.runner.S3BackupAnalysisRunner`: point it at one directory per
trial -- each holding that trial's topology, trajectories and, for the replica-exchange
diagnostics, its exchange log -- and it returns a ``Pipeline`` that analyses them through
the same injector a live run uses.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from amberstudio import Pipeline
from amberstudio.schedulers import ReferenceScheduler

from amberscope.flows import ScopeRerunFlow
from amberscope.injection import AnalysisSpec
from amberscope.injection.spec import is_target_attached
from amberscope.worknodes import ScopeRerunSource

from .keys import env_for_leg
from .stage import KIND_REMLOG, _seed_system_dir, collect_trial_payload, write_artifact_map

__all__ = ("LocalTrial", "local_rerun_pipeline")


@dataclass(frozen=True)
class LocalTrial:
    """One finished trial on local disk.

    Attributes
    ----------
    directory : Path
        Folder holding the trial's topology (``.parm7``), per-window trajectories
        (``<leg>_<system>_<lambda>.nc``) and, optionally, its exchange log
        (``remd_<system>.log``) and reference structure
        (``<leg>ref_<system>_<lambda>.rst7``).  With the reference structure present the
        RMSD analyses measure from it, as in a live run; without it they measure from
        the first analysed frame.  The files are linked or copied from here; the folder
        itself is not modified.
    trial : int
        Trial number.
    leg : str
        ``"complex"``, ``"binder"``, ``"binder_src"`` or ``"binder_dst"``.
    """

    directory: Union[str, Path]
    trial: int
    leg: str


def local_rerun_pipeline(
    sysname: str,
    trials: Sequence[LocalTrial],
    *,
    out: Union[str, Path],
    spec: Optional[AnalysisSpec] = None,
    states: Sequence[Union[str, float]] = ("first", "last"),
    flow_name: str = "abfe",
    target: str = "protein",
    max_cores: int = 4,
    **flow_kwargs: Any,
) -> Pipeline:
    """Build the pipeline that analyses finished trials stored on local disk.

    Parameters
    ----------
    sysname : str
        System name; the outputs land in ``<out>/<sysname>/``.
    trials : sequence of LocalTrial
        The trials to analyse.  At least one is required, and the first one must hold a
        topology and a trajectory: it seeds the system directory the pipeline scans.
    out : path
        Working directory of the rerun.  Created if missing.
    spec : AnalysisSpec, optional
        What to compute.  Defaults to ``AnalysisSpec.default()``.  A spec with the
        replica-exchange diagnostics needs an exchange log in every trial folder.
    states : sequence, default ``("first", "last")``
        λ windows to analyse; each named window needs its trajectory in the folder.
    flow_name : str, default ``"abfe"``
        Suffix of the per-trial node ids (``t<trial>_<leg>_<flow_name>``), and so of
        every analysis folder name.
    target : {"protein", "nucleic"}, default ``"protein"``
        Complex artifact family.
    max_cores : int, default 4
        Scheduler cores.  Not below ``spec.contacts_cores`` when contacts are requested.
    **flow_kwargs
        Forwarded to :class:`~amberscope.flows.ScopeRerunFlow` (``collect``, ``report``,
        ``ligands`` and so on).

    Returns
    -------
    Pipeline
        Ready for ``.launch()``.

    Raises
    ------
    ValueError
        With no trials, two trials that share a trial number and leg, or a
        replica-exchange spec and a trial folder without an exchange log.
    FileNotFoundError
        When a trial folder does not exist.

    Examples
    --------
    >>> from amberscope.rerun.local import LocalTrial, local_rerun_pipeline
    >>> pipeline = local_rerun_pipeline(  # doctest: +SKIP
    ...     "ejm31",
    ...     [LocalTrial(f"run/t{n}_{leg}_abfe", n, leg) for n in (1, 2, 3) for leg in ("complex", "binder")],
    ...     out="rerun",
    ...     spec=AnalysisSpec.default() | AnalysisSpec.rem(),
    ... )
    >>> pipeline.launch()  # doctest: +SKIP
    """
    if not trials:
        raise ValueError("local_rerun_pipeline needs at least one LocalTrial.")
    seen: set[tuple[int, str]] = set()
    for item in trials:
        key = (int(item.trial), item.leg)
        if key in seen:
            raise ValueError(f"Trial {item.trial} of leg '{item.leg}' is listed more than once.")
        seen.add(key)
        if not Path(item.directory).is_dir():
            raise FileNotFoundError(f"Trial folder does not exist: {item.directory}")

    cwd = Path(out).resolve()
    system_dir = cwd / sysname

    payloads = [
        collect_trial_payload(
            Path(item.directory).resolve(), trial=int(item.trial), leg=item.leg, env=env_for_leg(item.leg)
        )
        for item in trials
    ]
    spec = spec or AnalysisSpec.default()
    if any(is_target_attached(factory) for factory in spec.factories):
        without_log = [f"t{p.trial}_{p.leg}" for p in payloads if not p.of_kind(KIND_REMLOG)]
        if without_log:
            raise ValueError(
                f"The replica-exchange diagnostics need an exchange log (remd_<system>.log) in every trial folder; "
                f"none found for: {', '.join(without_log)}."
            )

    # Nothing is created on disk until every check above has passed.
    system_dir.mkdir(parents=True, exist_ok=True)
    write_artifact_map(system_dir, _seed_system_dir(system_dir, payloads[0]), target=target)

    sources = [
        ScopeRerunSource(
            f"t{payload.trial}_{payload.leg}_{flow_name}",
            trial_dir=payload.directory,
            trial=payload.trial,
            leg=payload.leg,
            env=payload.env,
            exchange=bool(payload.of_kind(KIND_REMLOG)),
            target=target,
        )
        for payload in payloads
    ]
    flow = ScopeRerunFlow(sources=sources, spec=spec, states=states, **flow_kwargs)
    pipeline = Pipeline(
        f"scopererun_{sysname}",
        cwd=cwd,
        scheduler=ReferenceScheduler(max_cores=max_cores, max_gpus=0),
        only_systems={sysname},
    )
    pipeline.append_flow(flow)
    return pipeline
