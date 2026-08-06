# artifacts

`amberscope.artifacts` holds the artifact classes describing every file amberscope's worknodes
write. New amberscope classes are `Scope*`-named with a `scope-*` prefix and `"scope"` in their
tags; classes that moved here from amberstudio keep their original identity so filename-driven
resolution keeps working.

See {doc}`../artifacts` for the per-class reference and {doc}`../extension-points` for how to add
one.

```{eval-rst}
.. automodapi:: amberscope.artifacts
   :no-inheritance-diagram:
```
