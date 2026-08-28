# Tutorials

Five short, task-oriented walkthroughs. Each one starts from a flow you already have (or a backup
you already wrote) and ends with an analysis subgraph attached to it, or with results in your hand.

They are deliberately thin: where a page needs to explain a mechanism rather than a task, it links
into {doc}`../injection` or {doc}`../rerun` instead of restating it.

## Which page

| If you want to… | Read |
|---|---|
| Attach analysis to a standard ABFE production run | {doc}`inject-abfe` |
| Do the same for a dual-topology RBFE edge (two ligands, one box) | {doc}`inject-rbfe` |
| Do the same for a CBFE edge (three legs, two environments) | {doc}`inject-cbfe` |
| Find out whether your λ ladder is actually mixing | {doc}`rem-diagnostics` |
| Analyse a run that has already finished — or that never had analysis wired in | {doc}`after-the-fact` |

Read {doc}`inject-abfe` first even if ABFE is not your method: it is where the shared
vocabulary — targets, windows, slices, environment gating, the `InjectionResult` — is introduced,
and the other pages assume it.

## Prerequisites

- **A matched amberscope / amberstudio pair.** The class-name and artifact-identity namespaces are
  global and flat across both packages, so an amberstudio old enough to still define
  `ProteinLigandContacts` crashes at import when installed beside amberscope. This is not a
  degraded feature; it is an unimportable environment. See the **Admin Guide** for installation.
- **A flow you can build.** Every snippet here builds a real amberstudio production flow and
  inspects the resulting DAG. None of them launches MD, so you can run all of them on a laptop
  with no Amber binaries and no GPU — building the graph is pure Python.
- **Familiarity with {doc}`../quickstart`.** These pages pick up where it leaves off.

For the amberstudio side — how the production flows themselves are built and run — see its own
tutorials: [basic](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_basic.html),
[RBFE](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_rbfe.html) and
[CBFE](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_cbfe.html). Those sites are
access-controlled; the sources live at `amberstudio/docs/user/tutorial_*.md` in a sibling checkout.

## Every snippet here is test-guarded

Each page ends with a footer naming the test module that pins it. Those modules live in
`tests/docs/` and run with the ordinary `pytest` suite. They build the graph and inspect it; they
never launch a pipeline, never touch S3, and never reach the network.

**No number on these pages is hand-derived.** Node counts, id lists and gated-factory sets are read
off the guard test's assertions. When the injector's arithmetic changes, the guard test fails and
the page is corrected from the new value — never the reverse.

```{toctree}
:maxdepth: 1

inject-abfe
inject-rbfe
inject-cbfe
rem-diagnostics
after-the-fact
```
