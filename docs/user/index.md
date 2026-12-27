# amberscope User Guide

This guide is for scientists attaching trajectory analysis to an amberstudio workflow: injecting
an analysis subgraph into an existing flow or pipeline, choosing which analyses run against which
lambda windows, and using the preset analysis flows. For installing amberscope and configuring its
optional extras, see the **Admin Guide**; for how the package works internally, how to read its
outputs programmatically, and how to add a new analysis worknode, see the **Dev Guide**.

amberscope is a standalone downstream package built on amberstudio. The dependency is strictly
one-way: amberscope imports amberstudio, never the reverse.

```{toctree}
:caption: Contents
:maxdepth: 1

quickstart
injection
analyses
flows
rerun
```

New here? Read {doc}`quickstart`, then pick the tutorial that matches your method. The tutorials
are task-oriented walkthroughs; the reference pages above are where each mechanism is explained in
full. Every tutorial snippet is pinned by a test in `tests/docs/`.

```{toctree}
:caption: Tutorials
:maxdepth: 2

tutorials/index
```
