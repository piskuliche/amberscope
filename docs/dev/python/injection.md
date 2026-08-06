# injection

`amberscope.injection` is the machinery that attaches an analysis subgraph to an existing flow or
pipeline: `inject_analysis` itself, the `AnalysisSpec` that declares which analyses run, and the
selectors that find the production trials to attach to.

See `injection` in the **User Guide** for the narrative, and {doc}`../extension-points` for how to
register a new analysis as a spec factory.

```{eval-rst}
.. automodapi:: amberscope.injection
   :no-inheritance-diagram:
```
