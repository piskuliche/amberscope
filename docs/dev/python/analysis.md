# analysis

`amberscope.analysis` is the public API for reading and plotting analysis outputs, in five layers:
`schema` declares what an output contains, `frames` provides the frame axis and densification
primitives, `load` reads any dialect into a tidy frame, `plot` turns those frames into plotly
figures, and `manifest` describes outputs for consumers that are not Python.

It deliberately sits *outside* `amberscope.artifacts`: that package star-imports its submodules and
`amberscope.analysis.schema` imports artifact classes, so nesting it there would create an import
cycle.

See {doc}`../load_and_plot` for the narrative walkthrough.

```{eval-rst}
.. automodapi:: amberscope.analysis
   :no-inheritance-diagram:
```
