==========
amberscope
==========

Trajectory-analysis worknodes, artifacts, and flows built on top of `amberstudio`_.

.. _amberstudio: https://gitlab.com/RutgersLBSR/amberstudio

* Free software: MIT license

What lives here
---------------

``amberscope`` owns the contact / bridge / dihedral / report family of trajectory
analysis:

* ``ProteinLigandContacts`` (ProLIF fingerprints)
* ``ProteinLigandSaltBridgeAnalysis`` / ``ProteinLigandWaterBridgeAnalysis``
* ``LigandRotatableBondDihedrals``
* ``ContactFrequencySummary`` / ``ContactBarcodePlot``
* ``AnalysisHTMLReport``

RMSD, RMSF, hydrogen bonds, water pockets, energy-term extraction, and the
alchemical (edgembar) analysis chain stay in ``amberstudio``.

It also adds three things ``amberstudio`` does not have:

* ``ScopeStateSlice`` -- the adapter that makes analysis behind ``LambdaMDRun``
  possible at all.
* ``inject_analysis()`` -- a DAG injector that bolts analysis subgraphs onto an
  existing flow or pipeline.
* ``ScopeTrialCollector`` / ``ScopeTrialReport`` -- per-trial aggregation into a
  trial-indexed CSV pair plus one self-contained HTML report.

The dependency direction is strictly one way: ``amberscope`` imports
``amberstudio``, never the other way around. Registration happens purely as an
import-time metaclass side effect; there are no entry points.

Analysing an alchemical run
---------------------------

``LambdaMDRun`` emits ``BaseTrajectoryStatesFile`` / ``BaseMdoutStates`` --
lambda-keyed *collections* that live in a different hierarchy from
``BaseTrajectoryFile``. Every trajectory-analysis worknode declares
``input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile)``, so none of them
can consume alchemical output directly. ``ScopeStateSlice`` bridges the gap: it
resolves a window at **run time** (``"first"``, ``"last"``, or an explicit
lambda, because the schedule is produced upstream during execution), forwards
topology and structure reference so the analysis node has the slice as its only
predecessor, and stamps ``stage`` / ``trial`` / ``reverse`` / ``lambda_value``
onto everything it emits.

``inject_analysis`` wires that up for you::

    import amberscope
    from amberstudio.flows import FlowABFEProduction
    from amberscope.injection import AnalysisSpec, inject_analysis, production_trials

    flow = FlowABFEProduction(name="abfe", heating_restraint_mask=":1-10",
                              end_trial_complex=4, end_trial_binder=2)
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        select=production_trials,
        states=("first", "last"),
    )
    print(len(result.created_nodes), result.provenance)

``AnalysisSpec`` presets compose with ``|``::

    spec = AnalysisSpec.rmsd() | AnalysisSpec.contacts() | AnalysisSpec.hbonds()

.. warning::

   **Mind the node count.** One analysis chain is created per
   ``(target, window)`` pair -- sharing a chain between two windows would make
   two ``ScopeStateSlice`` nodes emit the same trajectory artifact into one
   consumer and trip the scheduler's ancestor-collision guard.

   A default ``FlowABFEProduction`` has 4 complex + 2 binder production trials.
   With ``states=("first", "last")`` and ``AnalysisSpec.default()`` (5
   factories) that is ``6 x 2 x (1 slice + 5 analysis) = 72`` new work nodes,
   plus a collector and a report. Keep ``AnalysisSpec.default()`` lean, and
   narrow ``select=`` / ``states=`` when the graph gets uncomfortable.

Listing the flows
-----------------

``amberscope`` flows are visible to ``amberstudio``'s CLI::

    printflow --module amberscope.flows
    printflow --module amberscope.flows ScopeMDAnalysisFlow

.. warning::

   Class names and artifact ``(prefix, suffix, tags)`` triples are a single
   global namespace shared by ``amberstudio``, ``amberscope``, and
   ``ideayacustom``. An ``amberstudio`` old enough to still define the classes
   listed above will raise at import time when ``amberscope`` is also installed.
   Install a matched pair.

Installation
------------

From source (development)::

    git clone git@github.com:ATTMOS/amberscope.git
    cd amberscope
    pip install -e ".[dev,analysis]"

The ``analysis`` extra pulls ``prolif``, ``plotly``, and ``matplotlib``. Without
it, ``ProteinLigandContacts``, ``ContactBarcodePlot``, and ``AnalysisHTMLReport``
raise ``ImportError`` at construction time.

Requirements
------------

``amberscope`` depends on ``amberstudio``, which shells out to external Amber
binaries (``antechamber``, ``tleap``, ``ambpdb``, ``cpptraj``, ``pmemd``,
``pmemd.cuda``, ``pmemd.cuda_MPI``). These must be available on ``PATH`` via an
Amber installation.

Development
-----------

Validation, from the repository root::

    ruff check src tests
    mypy src tests
    pytest
    ruff format src tests

Unlike ``amberstudio`` and ``ideayacustom``, ``mypy.ini`` here does **not** set
``ignore_errors = True``; ``mypy src tests`` is expected to come back clean.

Integration tests are skipped unless ``TEST_AMBERSCOPE_INTEGRATION=1`` is set.
``amberscope`` ships no benchmark data of its own: those tests read
``amberstudio``'s ``tests/data/integration/`` fixtures from the sibling checkout
(override with ``TEST_AMBERSCOPE_AMBERSTUDIO_DATA``) and skip when it is absent.

Naming convention
-----------------

Newly authored ``amberscope`` classes are prefixed ``Scope`` (``ScopeStateSlice``,
``ScopeTrialSummaryCSV``, ...) so they cannot collide with ``amberstudio`` names.
Classes migrated out of ``amberstudio`` deliberately keep their original names,
prefixes, suffixes, and tags: renaming them would change the identity that
``ArtifactRegistry.create_instance_by_filename`` and ``artifactmap.yaml`` resolve
against.

Mirrors
-------

``origin`` is canonical and lives on GitHub. GitHub Actions mirrors ``main`` and
``dev`` to GitLab and ``gh`` automatically. Tags are mirrored only when they
point to commits on ``main``.

To release a new version:

1. Commit and push the release changes to ``main``.
2. Tag and push::

       git tag x.y.z
       git push origin x.y.z

   The package version is derived from the pushed tag.

Pushing a tag to ``origin`` triggers GitHub Actions, which mirrors the tag to
GitLab and ``gh``. The GitLab CI pipeline then builds the wheel and sdist and
publishes them to the GitLab Package Registry.
