"""Sphinx config for the amberscope Developer Guide.

This is the heavy guide: it imports amberscope so autodoc/automodapi can
document it, which means the full scientific stack (MDAnalysis, prolif, plotly,
pandas) must be importable.  The User and Admin guides deliberately do not --
see their own ``conf.py``.

Cross-guide links between the three *amberscope* guides are plain bold text, never
a ``{doc}`` role: each guide is an independent Sphinx project, so a ``{doc}``
pointing into another one cannot resolve and CI's ``-W`` turns that into a build
failure.

References into *amberstudio's* Developer Guide are different: they are ordinary
``py``-domain roles and resolve through intersphinx against the committed
inventory snapshot at ``docs/_inventories/amberstudio-dev/objects.inv`` -- no
network, no credentials.  This also makes the ``:class:`~amberstudio...``` roles
already written in amberscope docstrings resolve in this guide for free.  See
``docs/_inventories/README.md`` for provenance and refresh procedure.
"""

import os
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import Dict

sys.path.insert(0, os.path.abspath("../.."))

project = "amberscope Developer Guide"
copyright = "2026, Patricio Barletta"
author = "Patricio Barletta"

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx_automodapi.automodapi",
    "sphinx.ext.napoleon",
    "sphinx_copybutton",
    "sphinx_inline_tabs",
    "myst_parser",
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

source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}

# ``toc.duplicate_entry`` and ``autodoc.duplicate`` fire on automodapi's
# generated stubs, which are otherwise correct.  Strictness comes from CI's
# ``-W`` flag rather than from ``nitpicky`` here.
suppress_warnings = [
    "toc.duplicate_entry",
    "autodoc.duplicate",
]

# Render numpydoc ``Attributes`` sections as ``:ivar:`` fields rather than
# standalone ``.. attribute::`` directives.  With the default (False) those
# directives collide with the ``.. autoattribute::`` stubs automodapi
# generates for the same names, producing "duplicate object description"
# warnings -- which ``-W`` would make fatal.
napoleon_use_ivar = True

templates_path = ["_templates"]

myst_enable_extensions = ["attrs_block", "colon_fence"]
myst_number_code_blocks = ["bash"]

# -- Options for HTML output -------------------------------------------------

html_theme = "sphinx_rtd_theme"
html_theme_options = {
    "navigation_depth": 3,
    "collapse_navigation": False,
}
html_static_path = ["_static"]

master_doc = "index"
language: str = "en"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

# Only the `python/` API reference actually imports amberscope -- every other dev
# page is prose. amberstudio is published to a private GitLab registry rather than
# PyPI, so the GitLab Pages job cannot install it; setting this env var drops the
# API reference and lets that job publish the rest of the dev guide with nothing
# but the Sphinx toolchain (see docs/requirements.txt).
#
# `toc.excluded` is suppressed because index.md's second toctree still names
# python/index, which -W would otherwise treat as an error. The complete guide,
# API reference included, is built by .github/workflows/docs-to-s3.yml.
SKIP_API = bool(os.environ.get("AMBERSCOPE_DOCS_SKIP_API"))
if SKIP_API:
    exclude_patterns += ["python/**", "python"]
    suppress_warnings.append("toc.excluded")

pygments_style = "sphinx"
todo_include_todos = False
autosummary_generate = True

# Version comes from the *installed* package, which hatch-vcs derives from git
# tags -- so a shallow clone in CI reports "0+unknown" unless it fetches tags.
try:
    release = _pkg_version("amberscope")
except PackageNotFoundError:  # pragma: no cover - docs built without an install
    release = "0+unknown"
version = release

# -- Options for LaTeX output ------------------------------------------

latex_elements: Dict[str, str] = {}

latex_documents = [
    (master_doc, "amberscope.tex", "amberscope Documentation", author, "manual"),
]

man_pages = [(master_doc, "amberscope", "amberscope Documentation", [author], 1)]

texinfo_documents = [
    (master_doc, "amberscope", "amberscope Documentation", author, "amberscope"),
]
