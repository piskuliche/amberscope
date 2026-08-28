==========
amberscope
==========

Trajectory-analysis worknodes, artifacts, and flows built on top of `amberstudio <https://github.com/ATTMOS/amberstudio>`__.

* Free software: MIT license
* Documentation: three Sphinx guides under `docs/ <https://github.com/ATTMOS/amberscope/tree/main/docs>`__ (user, admin, dev). Build them locally (see `Build documentation`_) or read the sources; the published sites are access-controlled, so there is no public URL. The publish pipeline itself is described in ``docs/admin/docs-pipeline.md``.

Overview
--------

``amberscope`` provides structural analysis of Amber MD and alchemical free-energy trajectories:

**Trajectory analysis (migrated from amberstudio):**

* ``ProteinLigandContacts`` -- protein-ligand contact fingerprints (ProLIF)
* ``ProteinLigandSaltBridgeAnalysis``, ``ProteinLigandWaterBridgeAnalysis`` -- structural interactions
* ``LigandRotatableBondDihedrals`` -- ligand torsion analysis
* ``ContactFrequencySummary``, ``ContactBarcodePlot`` -- aggregate contact analysis
* ``AnalysisHTMLReport`` -- interactive HTML dashboard

**New capabilities:**

* ``ScopeStateSlice`` -- adapter enabling analysis of alchemical (``LambdaMDRun``) trajectories
* ``inject_analysis()`` -- DAG injector to bolt analysis subgraphs onto any flow
* ``ScopeTrialCollector``, ``ScopeTrialReport`` -- per-trial aggregation into CSVs and HTML report
* ``Watpocket`` -- water penetration pocket analysis (migrated from amberstudio)
* ``TrajectoryAnalysisFlow``, runners -- S3/tar-backed trajectory analysis (migrated from ideayacustom)

The dependency direction is **strictly one way:** ``amberscope`` imports ``amberstudio``, never the other way around. Registration happens as an import-time metaclass side effect with no entry points or plugin system.

Quick example
-------------

Inject analysis into a flow::

    import amberscope
    from amberstudio.flows import FlowABFEProduction
    from amberscope.injection import AnalysisSpec, inject_analysis, production_trials

    flow = FlowABFEProduction(
        name="abfe",
        heating_restraint_mask=":1-10",
        end_trial_complex=4,
        end_trial_binder=2
    )

    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd() | AnalysisSpec.contacts() | AnalysisSpec.hbonds(),
        select=production_trials,
        states=("first", "last"),
    )

    print(f"Injected {len(result.created_nodes)} nodes")

Compose specs with ``|`` to build larger analysis pipelines::

    spec = (
        AnalysisSpec.rmsd()
        | AnalysisSpec.contacts()
        | AnalysisSpec.hbonds()
        | AnalysisSpec.bridges()
    )

Key design points
-----------------

**Alchemical analysis:** ``LambdaMDRun`` emits lambda-keyed trajectory collections that are incompatible with standard trajectory-analysis nodes. ``ScopeStateSlice`` resolves one window (``"first"``, ``"last"``, or a lambda value) at run time and forwards topology so the analysis node has only one predecessor, avoiding the scheduler's ancestor-collision guard.

**One analysis chain per (target, window):** Sharing an analysis node between two windows violates the ancestor-collision guard. The injector creates one complete chain per ``(target, window)`` pair.

**Cost arithmetic:** A default ``FlowABFEProduction`` (6 production trials) with ``states=("first", "last")`` (2 windows) and ``AnalysisSpec.default()`` (5 factories) = ``6 × 2 × (1 slice + 5 analysis) = 72`` new nodes plus collector and reporter. Keep specs lean and narrow selectors when needed.

**Matched amberstudio version required:** Old amberstudio that still defines the migrated classes crashes at import time. Always use a matched pair.

Installation
------------

Clone and install in editable mode::

    git clone git@github.com:ATTMOS/amberscope.git
    cd amberscope
    pip install -e ".[all]"

Extras: ``analysis`` (deprecated, empty alias), ``watpocket``, ``aws``, ``dev``, ``docs``.

.. _Build documentation:

Build documentation
-------------------

The docs are **three independent Sphinx projects**, one per audience, each with its own
``conf.py``: ``docs/user/`` (running amberscope), ``docs/admin/`` (installing and operating it),
and ``docs/dev/`` (developing it, including the ``sphinx-automodapi`` API reference). Build them
the way CI does -- with ``-W``, so a Sphinx warning fails the build::

    pip install -e ".[docs]"
    rm -rf docs/dev/api
    for guide in dev admin user; do sphinx-build -W -b html docs/$guide docs/build/$guide; done

Each guide lands in ``docs/build/<guide>/index.html``. ``docs/Makefile`` is a thin dispatcher over
the same three targets (``make -C docs all``); CI calls ``sphinx-build`` directly.

The **dev** guide imports ``amberscope``, so it needs ``amberstudio`` and the scientific stack
importable. Without them, build the prose only -- this drops the ``python/`` API reference::

    pip install -r docs/requirements.txt
    AMBERSCOPE_DOCS_SKIP_API=1 make -C docs all

``docs/admin/docs-pipeline.md`` documents the publish pipeline (DocHub and GitLab Pages), the
committed intersphinx inventory, and why cross-guide links are plain bold text.

Requirements
------------

``amberscope`` depends on ``amberstudio``, which requires Amber/AmberTools binaries on ``PATH`` (``tleap``, ``antechamber``, ``pdb4amber``, ``pmemd``, ``pmemd.cuda``, etc.).

Development and testing
-----------------------

Run validation from the repository root::

    ruff check src tests
    mypy src tests
    pytest

Unlike ``amberstudio`` and ``ideayacustom``, ``mypy.ini`` does **not** set ``ignore_errors = True``. Code must type-check clean.

Integration tests (skipped by default)::

    TEST_AMBERSCOPE_INTEGRATION=1 pytest

Tests read amberstudio's ``tests/data/integration/`` fixtures from the sibling worktree. Skip when absent.

Naming conventions
------------------

**New classes:** Prefix with ``Scope*`` and use ``scope-*`` artifact prefixes (e.g., ``ScopeStateSlice``, ``ScopeTrialSummaryCSV``).

**Moved classes:** Keep original names and ``(prefix, suffix, tags)`` triples. Renaming breaks ``ArtifactRegistry`` filename-driven resolution and existing ``artifactmap.yaml`` files.

The class-name and artifact-identity namespaces are global and flat across ``amberstudio`` + ``amberscope`` + ``ideayacustom``. Collisions are detected at import time.

Mirrors and releases
--------------------

``origin`` is canonical on GitHub. GitHub Actions mirrors ``main`` and ``dev`` to GitLab and ``gh``. Tags are mirrored only when they point to commits on ``main``.

To release::

    git tag x.y.z
    git push origin x.y.z

The package version is derived from the tag. Pushing to ``origin`` triggers GitHub Actions, which mirrors to GitLab and ``gh``. GitLab CI then publishes the wheel and sdist to the GitLab Package Registry.
