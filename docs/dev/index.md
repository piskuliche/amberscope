# amberscope Developer Guide

This guide is for people extending or maintaining amberscope itself: the analysis output contract
every worknode's files obey, the public `load`/`plot` API for reading those files, how to add a new
analysis worknode or artifact, the per-worknode and per-artifact reference, and the record of what
moved out of amberstudio and ideayacustom. For attaching analysis to a workflow, see the
**User Guide**; for installing and operating amberscope, see the **Admin Guide**.

Start with {doc}`extension-points` if you are adding an analysis worknode — it is the ordered
recipe, and several of its steps fail the test suite rather than failing loudly at runtime.

```{toctree}
:caption: Contents
:maxdepth: 1

development
extension-points
worknodes
artifacts
load_and_plot
migration
```

```{toctree}
:caption: Python API Reference
:maxdepth: 1

python/index
```
