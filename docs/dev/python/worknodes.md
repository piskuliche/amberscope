# worknodes

`amberscope.worknodes` holds the analysis worknodes themselves, plus the adapter
(`ScopeStateSlice`), the aggregation nodes (`ScopeTrialCollector`, `ScopeTrialReport`) and the S3
uploader (`ScopeS3AnalysisBackup`).

Each subclasses one of amberstudio's three base shapes and is decorated with
`@worknodehelper(...)`, which declares its input and output artifact contract. See
{doc}`../worknodes` for the per-node reference and {doc}`../extension-points` for the recipe.

```{eval-rst}
.. automodapi:: amberscope.worknodes
   :no-inheritance-diagram:
```
