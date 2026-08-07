"""Sphinx config for the amberscope User Guide.

This is a lightweight guide: it does NOT import the amberscope package (no
autodoc/automodapi), so it builds in seconds without the scientific stack --
no MDAnalysis, no prolif, no plotly.  Keep it that way; the moment this guide
imports amberscope it stops being buildable in a bare docs environment.

Cross-guide links are plain bold text, never a ``{doc}`` role: each guide is an
independent Sphinx project, so a ``{doc}`` pointing into another one cannot
resolve and CI's ``-W`` turns that into a build failure.
"""

project = "amberscope User Guide"
copyright = "2026, Patricio Barletta"
author = "Patricio Barletta"

extensions = ["myst_parser", "sphinx_copybutton", "sphinxcontrib.mermaid"]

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
