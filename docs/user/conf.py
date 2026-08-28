"""Sphinx config for the amberscope User Guide.

This is a lightweight guide: it does NOT import the amberscope package (no
autodoc/automodapi), so it builds in seconds without the scientific stack --
no MDAnalysis, no prolif, no plotly.  Keep it that way; the moment this guide
imports amberscope it stops being buildable in a bare docs environment.

Cross-guide links between the three *amberscope* guides are plain bold text, never
a ``{doc}`` role: each guide is an independent Sphinx project, so a ``{doc}``
pointing into another one cannot resolve and CI's ``-W`` turns that into a build
failure.

References into *amberstudio's* Developer Guide are different: they are ordinary
``py``-domain roles (``{py:class}`~amberstudio.flows.FlowABFEProduction```) and
resolve through intersphinx against the committed inventory snapshot at
``docs/_inventories/amberstudio-dev/objects.inv`` -- no network, no credentials.
See ``docs/_inventories/README.md`` for its provenance and refresh procedure.
Links to amberstudio *narrative* pages (tutorials) stay plain Markdown links: the
inventory covers only the dev guide's Python API.
"""

import os

project = "amberscope User Guide"
copyright = "2026, Patricio Barletta"
author = "Patricio Barletta"

extensions = [
    "myst_parser",
    "sphinx_copybutton",
    "sphinxcontrib.mermaid",
    "sphinx.ext.intersphinx",
]

# Where a reader *lands* when clicking a resolved amberstudio reference. What
# actually resolves at build time is the committed local inventory below, so this
# is a link base only. Both published amberstudio sites are access-controlled;
# override this per deployment rather than assuming it is publicly reachable.
_AMBERSTUDIO_DOCS_URL = os.environ.get(
    "AMBERSCOPE_AMBERSTUDIO_DOCS_URL",
    "https://rutgerslbsr.gitlab.io/amberstudio/dev/",
)

# The local inventory path is resolved relative to this guide's srcdir.
intersphinx_mapping = {
    "amberstudio": (_AMBERSTUDIO_DOCS_URL, "../_inventories/amberstudio-dev/objects.inv"),
}

myst_enable_extensions = ["attrs_block", "colon_fence"]

source_suffix = {
    ".md": "markdown",
    ".rst": "restructuredtext",
}
master_doc = "index"
language = "en"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

templates_path = ["_templates"]

html_theme = "sphinx_rtd_theme"
