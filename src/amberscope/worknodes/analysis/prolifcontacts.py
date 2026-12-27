"""ProLIF protein-ligand interaction fingerprinting.

One work node, :class:`ProteinLigandContacts`, plus the two readers that turn its
wide output matrix back into a DataFrame.  It writes
:class:`~amberscope.artifacts.analysis.ProLIFContactsCSVFile` (a frame x
interaction boolean matrix, the ``prolif-wide`` dialect) and, optionally,
:class:`~amberscope.artifacts.analysis.ProLIFLigNetworkHTML` (ProLIF's interactive
LigNetwork diagram).

Two things about it are easy to get wrong:

**Selections are MDAnalysis selection strings, not Amber masks.**  This node
selects through :class:`MDAnalysis.core.universe.Universe`, so ``"resname LIG"``
and ``"protein"`` are the vocabulary -- ``":1"`` or ``":1-290"`` match zero atoms
and fail at *run* time with ``ValueError: Ligand selection matched 0 atoms``, long
after the DAG was built.  Under dual-topology injection the selections are
``"resname L01"`` / ``"resname L02"`` (what amberstudio's ``BaseEdgeBuilder``
writes to the topology), never the Amber masks ``:1`` / ``:2``.

**It is ligand-scoped.**  ``analysis_label`` is stamped into every output path via
amberstudio's ``labeled_output_path``, which is what keeps two ligands' outputs from
colliding when the injector runs this factory once per
:class:`~amberscope.injection.LigandTarget`.

Two derived nodes consume the CSV rather than the trajectory --
:class:`~amberscope.worknodes.analysis.contactsummary.ContactFrequencySummary` and
:class:`~amberscope.worknodes.analysis.contactsummary.ContactBarcodePlot` -- which
is why ``AnalysisSpec.contacts()`` is one factory plus two derived ones.
"""

import logging
import warnings
from pathlib import Path
from typing import Any, Literal, Optional

import MDAnalysis as mda

import pandas as pd

try:
    import prolif
except ImportError:
    # The sentinel is what `__init__` checks, so the module stays importable on a
    # `--no-deps` install.  Annotated for mypy because the name is bound to a
    # module in the happy path.
    prolif = None  # type: ignore[assignment]

import attrs
from amberstudio.artifacts import ArtifactContainer, BaseTopologyFile, BaseTrajectoryFile
from amberstudio.primitives import ResourceRequest, dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import labeled_output_path, validate_analysis_label

from amberscope.analysis import read_table, write_manifest
from amberscope.worknodes.analysis.bridges import split_image_frames
from amberscope.artifacts.analysis import (
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
)

__all__ = (
    "ProteinLigandContacts",
    "_load_prolif_contacts_dataframe",
    "_prolif_contacts_to_long_dataframe",
)


#: Frame count above which the node warns that the fingerprint will take a long time.
MANY_FRAMES_WARNING = 2000


def _load_prolif_contacts_dataframe(filepath: Path) -> pd.DataFrame:
    """Read a ProLIF contact matrix through the package's canonical reader.

    The four-level ``header=[0, 1, 2, 3], index_col=0`` parse is *declared* on
    :class:`~amberscope.artifacts.analysis.ProLIFContactsCSVFile` as the
    ``prolif-wide`` dialect, so :func:`amberscope.analysis.load.read_table` is
    the only place that knows it.  Restating the parse here is what let this
    module and the report drift apart in the first place.

    Parameters
    ----------
    filepath : Path
        The ProLIF contacts CSV.

    Returns
    -------
    pandas.DataFrame
        The wide boolean matrix, its index named ``"frame"``.

    Raises
    ------
    ValueError
        If the file is missing, empty or unparseable.  ``read_table`` returns
        ``None`` rather than raising, but every caller here needs the table, so
        the ``None`` is turned into the error the callers already expect --
        ``_try_and_skip`` catches ``ValueError``.
    """
    dataframe = read_table(filepath, ProLIFContactsCSVFile)
    if dataframe is None:
        err_msg = f"Could not read '{filepath}' as a ProLIF contact matrix: missing, empty or unparseable."
        raise ValueError(err_msg)
    dataframe.index.name = "frame"
    return dataframe


def _prolif_contacts_to_long_dataframe(filepath: Path) -> pd.DataFrame:
    """Expand a wide ProLIF table into one boolean contact row per frame.

    Consumes :func:`_load_prolif_contacts_dataframe`'s output, so the file is
    read exactly once and only by ``read_table``.
    """
    dataframe = _load_prolif_contacts_dataframe(filepath).fillna(0)
    present = dataframe.astype(bool)
    long_df = present.stack(list(range(present.columns.nlevels))).reset_index()
    long_df.columns = ["frame", "ligand", "protein", "interaction", "atoms", "present"]
    # ProLIF writes three header levels (ligand, protein, interaction).  The reader asks
    # for a fourth, which pandas fills with a placeholder; that is not an atom list.
    long_df["atoms"] = long_df["atoms"].where(~long_df["atoms"].astype(str).str.startswith("Unnamed:"), "")
    long_df["present"] = long_df["present"].astype(bool)
    return long_df


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(ProLIFContactsCSVFile, ProLIFLigNetworkHTML),
    enforce_output_types=False,
)
class ProteinLigandContacts(BaseSingleWorkNode):
    """Fingerprint protein-ligand interactions with ProLIF, frame by frame.

    Consumes a topology plus a trajectory and writes one boolean matrix row per
    frame: which (ligand atom group, protein residue, interaction type) triples were
    present.  Everything downstream -- occupancy, the contact barcode, the report's
    interaction-count plot -- is a reduction over that matrix.

    Parameters
    ----------
    wnid : str
        Work node id.
    ligand_selection : str, default ``"resname LIG"``
        **MDAnalysis** selection for the ligand.  Not an Amber mask; ``":1"``
        matches nothing.  Dual-topology RBFE uses ``"resname L01"`` / ``"resname L02"``.
    protein_selection : str, default ``"protein"``
        **MDAnalysis** selection for the receptor.
    interactions : list[str], optional
        ProLIF interaction names to compute.  ``None`` uses ProLIF's default set.
    start, stop : int, optional
        Frame slice bounds, in frames.  ``None`` means "from the beginning" /
        "to the end".
    step : int, default ``1``
        Frame stride.  Must be ``>= 1``.
    n_jobs : int, optional
        ProLIF worker processes.  Defaults to ``compute.cores``.  Given without
        ``compute``, the node requests ``ResourceRequest(cores=n_jobs)``.  Passing
        both ``n_jobs`` and a ``compute`` with a *different* ``cores`` is an error
        rather than a silent choice: the scheduler allocates against
        ``compute.cores``, so the two disagreeing means the node either
        over-subscribes or wastes a core.
    parallel_strategy : ``"chunk"`` or ``"queue"``, optional
        ProLIF's parallelisation strategy.  ``None`` leaves ProLIF's default.
    write_lignetwork_html : bool, default ``True``
        Also emit the LigNetwork diagram.
    lignetwork_kind : ``"aggregate"`` or ``"frame"``, default ``"aggregate"``
        Diagram over the whole trajectory, or over one frame.
    lignetwork_frame : int, default ``0``
        Which frame, when ``lignetwork_kind="frame"``.
    lignetwork_display_all : bool, default ``False``
        Draw every interaction, not only those above ``lignetwork_threshold``.
    lignetwork_threshold : float, default ``0.3``
        Minimum occupancy (0-1) for an interaction to be drawn.
    lignetwork_width, lignetwork_height : str, defaults ``"100%"`` / ``"500px"``
        CSS dimensions of the embedded diagram.
    lignetwork_fontsize : int, default ``20``
        Diagram label font size, in points.  Must be ``>= 1``.
    lignetwork_show_interaction_data : bool, default ``False``
        Annotate diagram edges with their occupancy values.
    analysis_label : str, optional
        Ligand label stamped into the output filenames through amberstudio's
        ``labeled_output_path``.  Validated with ``validate_analysis_label``, so it
        is filename-safe and cannot contain the label separator.  The injector sets
        this per :class:`~amberscope.injection.LigandTarget`; leave it ``None`` for
        a single-ligand system.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Raises
    ------
    ImportError
        If ``prolif`` is not importable.  Raised from ``__init__``, never from
        ``_run``, so a misconfigured environment fails at DAG-build time.
    ValueError
        If ``step < 1``, ``n_jobs < 1``, ``n_jobs`` conflicts with an explicit
        ``compute.cores``, ``parallel_strategy`` is not one of ``None``/``"chunk"``/
        ``"queue"``, ``lignetwork_kind`` is not ``"aggregate"``/``"frame"``,
        ``lignetwork_frame < 0``, ``lignetwork_threshold`` is outside ``[0, 1]``,
        or ``lignetwork_fontsize < 1``.  Also at run time if either selection
        matches zero atoms.

    See Also
    --------
    amberscope.worknodes.analysis.contactsummary.ContactFrequencySummary
        Derived node: per-interaction occupancy over the matrix.
    amberscope.worknodes.analysis.contactsummary.ContactBarcodePlot
        Derived node: the same matrix drawn as a presence barcode.
    amberscope.analysis.schema.SCHEMAS
        The authority on which columns of the output CSV are observables.

    Examples
    --------
    Built directly, for a hand-wired flow:

    >>> from amberstudio.primitives import ResourceRequest
    >>> from amberscope.worknodes import ProteinLigandContacts
    >>> node = ProteinLigandContacts(  # doctest: +SKIP
    ...     "contacts_t0",
    ...     ligand_selection="resname LIG",
    ...     protein_selection="protein",
    ...     compute=ResourceRequest(cores=4),
    ... )

    Far more usually, through the injector -- ``AnalysisSpec.contacts()`` builds
    this node plus its two derived consumers, once per ``(target, window)``:

    >>> from amberscope.injection import AnalysisSpec, inject_analysis
    >>> spec = AnalysisSpec.contacts(ligand_selection="resname LIG")
    >>> len(spec)
    3
    >>> result = inject_analysis(flow, spec, states=("last",))  # doctest: +SKIP

    Note the injector asks for four cores by default
    (``compute=ResourceRequest(cores=4)``, from ``AnalysisSpec.contacts_cores``); a
    scheduler with fewer ``max_cores`` refuses it at launch.
    """

    def __init__(
        self,
        wnid: str,
        *args,
        ligand_selection: str = "resname LIG",
        protein_selection: str = "protein",
        interactions: Optional[list[str]] = None,
        start: Optional[int] = None,
        stop: Optional[int] = None,
        step: int = 1,
        n_jobs: Optional[int] = None,
        parallel_strategy: Optional[Literal["chunk", "queue"]] = None,
        write_lignetwork_html: bool = True,
        lignetwork_kind: Literal["aggregate", "frame"] = "aggregate",
        lignetwork_frame: int = 0,
        lignetwork_display_all: bool = False,
        lignetwork_threshold: float = 0.3,
        lignetwork_width: str = "100%",
        lignetwork_height: str = "500px",
        lignetwork_fontsize: int = 20,
        lignetwork_show_interaction_data: bool = False,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        requested_compute: Optional[ResourceRequest] = kwargs.get("compute")
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if prolif is None:
            err_msg = (
                "prolif is required by amberscope but is not importable. "
                "Cannot use this worknode. Reinstall with: pip install amberscope"
            )
            node_logger.error(err_msg)
            raise ImportError(err_msg)
        if step < 1:
            err_msg = f"step must be >= 1. Got: {step}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if n_jobs is not None and n_jobs < 1:
            err_msg = f"n_jobs must be >= 1 or None. Got: {n_jobs}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if n_jobs is not None and requested_compute is not None and n_jobs != requested_compute.cores:
            err_msg = (
                "ProteinLigandContacts received conflicting CPU settings: "
                f"compute.cores={requested_compute.cores} and n_jobs={n_jobs}. Set one or make them equal."
            )
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if parallel_strategy not in (None, "chunk", "queue"):
            err_msg = f"parallel_strategy must be one of None, 'chunk', or 'queue'. Got: {parallel_strategy}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if lignetwork_kind not in ("aggregate", "frame"):
            err_msg = f"lignetwork_kind must be 'aggregate' or 'frame'. Got: {lignetwork_kind}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if lignetwork_frame < 0:
            err_msg = f"lignetwork_frame must be >= 0. Got: {lignetwork_frame}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if not 0.0 <= lignetwork_threshold <= 1.0:
            err_msg = f"lignetwork_threshold must be between 0 and 1. Got: {lignetwork_threshold}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if lignetwork_fontsize < 1:
            err_msg = f"lignetwork_fontsize must be >= 1. Got: {lignetwork_fontsize}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)

        self.analysis_label = validate_analysis_label(analysis_label)
        self.ligand_selection = ligand_selection
        self.protein_selection = protein_selection
        self.interactions = interactions
        self.start = start
        self.stop = stop
        self.step = step
        # One ProLIF worker per scheduler core: `n_jobs` and `compute.cores` are kept equal.
        self.n_jobs = self.compute.cores if n_jobs is None else n_jobs
        if self.compute.cores != self.n_jobs:
            # `evolve` keeps every other field of the request (and re-runs its validators).
            self.compute = attrs.evolve(self.compute, cores=self.n_jobs)
        self.parallel_strategy = parallel_strategy
        self.write_lignetwork_html = write_lignetwork_html
        self.lignetwork_kind = lignetwork_kind
        self.lignetwork_frame = lignetwork_frame
        self.lignetwork_display_all = lignetwork_display_all
        self.lignetwork_threshold = lignetwork_threshold
        self.lignetwork_width = lignetwork_width
        self.lignetwork_height = lignetwork_height
        self.lignetwork_fontsize = lignetwork_fontsize
        self.lignetwork_show_interaction_data = lignetwork_show_interaction_data

    def _run(
        self,
        *,
        cwd: dirpath_t,
        sysname: str,
        binpath: Optional[filepath_t] = None,
        **kwargs,
    ) -> Any:
        out_csv = labeled_output_path(self.work_dir, ProLIFContactsCSVFile, self.analysis_label)
        out_html = labeled_output_path(self.work_dir, ProLIFLigNetworkHTML, self.analysis_label)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv, out_html=out_html):
            return self.output_artifacts  # type: ignore[has-type]

        in_top = Path(self.input_artifacts["BaseTopologyFile"])
        in_trj = Path(self.input_artifacts["BaseTrajectoryFile"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            universe = mda.Universe(in_top, in_trj)

        ligand_atoms = universe.select_atoms(self.ligand_selection)
        if len(ligand_atoms) == 0:
            err_msg = f"Ligand selection matched 0 atoms: {self.ligand_selection}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        protein_atoms = universe.select_atoms(self.protein_selection)
        if len(protein_atoms) == 0:
            err_msg = f"Protein selection matched 0 atoms: {self.protein_selection}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        n_analysed = len(range(*slice(self.start, self.stop, self.step).indices(len(universe.trajectory))))
        if n_analysed > MANY_FRAMES_WARNING:
            self.node_logger.warning(
                f"Contact fingerprint over {n_analysed} frames (step={self.step}); expect roughly 0.4 s per frame "
                "for a protein of a few thousand atoms on 4 cores. Raise `step` (AnalysisSpec.contacts_step) "
                "to shorten it."
            )

        # ProLIF reads the stored coordinates as they are, so a ligand the engine wrapped
        # away from the protein would show no contacts.  Say so rather than report zeros.
        split = split_image_frames(universe.trajectory[self.start : self.stop : self.step], ligand_atoms, protein_atoms)
        if split:
            self.node_logger.warning(
                f"Ligand and protein are stored in different periodic images in {len(split)} analysed frame(s) "
                f"(first: {split[0]}). Contacts in those frames are missed; re-image the trajectory around the "
                "complex before analysing it."
            )

        fingerprint = prolif.Fingerprint(self.interactions)
        fingerprint.run(
            universe.trajectory[self.start : self.stop : self.step],
            ligand_atoms,
            protein_atoms,
            progress=False,
            n_jobs=self.n_jobs,
            parallel_strategy=self.parallel_strategy,
        )
        dataframe = fingerprint.to_dataframe()
        dataframe.to_csv(out_csv)
        if self.write_lignetwork_html:
            ligand_mol = prolif.Molecule.from_mda(ligand_atoms)
            from prolif.plotting.network import LigNetwork

            ligplot = LigNetwork.from_fingerprint(
                fp=fingerprint,
                ligand_mol=ligand_mol,
                kind=self.lignetwork_kind,
                frame=self.lignetwork_frame,
                display_all=self.lignetwork_display_all,
                threshold=self.lignetwork_threshold,
            )
            ligplot.save(
                out_html,
                width=self.lignetwork_width,
                height=self.lignetwork_height,
                fontsize=self.lignetwork_fontsize,
                show_interaction_data=self.lignetwork_show_interaction_data,
            )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv, out_html=out_html)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path, out_html: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv, out_html=out_html)
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path, out_html: Path) -> ArtifactContainer:
        """Resolve this node's outputs and describe them in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        would otherwise become unskippable the moment a manifest were required
        to pre-exist.
        """
        if not out_csv.exists():
            err_msg = f"Expected ProteinLigandContacts output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ProLIFContactsCSVFile(out_csv)]
        if self.write_lignetwork_html:
            if not out_html.exists():
                err_msg = f"Expected ProteinLigandContacts LigNetwork output not found: {out_html}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
            artifacts.append(ProLIFLigNetworkHTML(out_html))
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
