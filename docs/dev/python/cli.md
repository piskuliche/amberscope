# cli

`amberscope.cli` holds the package's console entry points. There is currently one, declared in
`pyproject.toml` under `[project.scripts]`:

```
scopererun = "amberscope.cli.rerun:scopererun"
```

`scopererun` re-runs trajectory and REM analysis over an existing `S3Backup` prefix, stages the
payload locally, publishes the results in the same key shape a live run produces, and reaps the
staged tree once publication is verified. It supports whole-campaign sweeps with automatic CBFE leg
partitioning, an aggregate download budget, and keep-going semantics. All of the work happens in
{doc}`rerun`'s `S3BackupAnalysisRunner`; this module is argument parsing and error translation.

`amberscope/__init__.py` deliberately does **not** import this package, and
`amberscope.cli.__all__` is `()`: importing it eagerly would pull `argparse` and the whole S3 stack
into every library import. `scopererun --help` in particular must work without the `aws` extra
installed, which is why `cli.rerun.DEFAULT_MAX_CORES` derives its value from
`AnalysisSpec.contacts_min_cores` rather than importing it from the runner.

`main(argv=None)` accepts an injected argument vector, which is how `tests/cli/test_rerun_cli.py`
drives the parser without installing the console script.

For invocation, flags, and the output contract, see `rerun` in the **User Guide**.

## rerun

```{eval-rst}
.. automodapi:: amberscope.cli.rerun
   :no-inheritance-diagram:
```
