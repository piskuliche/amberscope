"""The per-worknode analysis manifest artifact.

Every analysis work node emits, alongside its scientific outputs, one small JSON
document describing them: which files it wrote, which artifact class each one
is, how it is encoded, what its columns mean, and which of them are trial
metrics.  That description is derived entirely from
:data:`amberscope.analysis.schema.SCHEMAS` -- nothing here, and nothing in
:mod:`amberscope.analysis.manifest`, carries per-node knowledge.

This is a *new* amberscope class, so the naming rule applies in full: the class
name starts with ``Scope``, the ``prefix`` starts with ``scope-``, and ``tags``
contains ``"scope"``.  The ``ArtifactRegistry`` name namespace and its
``(prefix, suffix, tags)`` namespace are global and flat across
amberstudio + amberscope + ideayacustom, so a collision is an import-time crash
rather than a warning.
"""

from amberstudio.artifacts.analysis.misc import BaseJSONFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.primitives import filepath_t

__all__ = ("ScopeAnalysisManifestJSON",)


@fileartifact
class ScopeAnalysisManifestJSON(BaseJSONFile):
    """Machine-readable description of one analysis work node's outputs.

    The document is written by
    :func:`amberscope.analysis.manifest.write_manifest` and read back by
    :func:`amberscope.analysis.manifest.read_manifest`.  Its filename embeds
    both the system name *and* the emitting work node id, because every analysis
    node writes one and they all travel to ``flow.leaf``, whose
    ``WorkNodeDummy`` copies each input artifact into a single work directory.

    Examples
    --------
    >>> ScopeAnalysisManifestJSON.prefix, ScopeAnalysisManifestJSON.suffix
    ('scope-manifest', '.json')
    """

    prefix: str = "scope-manifest"
    suffix: str = ".json"
    tags: tuple[str, ...] = ("scope", "manifest")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
