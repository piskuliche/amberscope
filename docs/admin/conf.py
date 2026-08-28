"""Sphinx config for the amberscope Admin Guide.

This is a lightweight guide: it does NOT import the amberscope package (no
autodoc/automodapi), so it builds in seconds without the scientific stack.
Keep it that way -- an admin reading about how to install amberscope should not
need amberscope installed to read the page.

Cross-guide links between the three *amberscope* guides are plain bold text, never
a ``{doc}`` role: each guide is an independent Sphinx project, so a ``{doc}``
pointing into another one cannot resolve and CI's ``-W`` turns that into a build
failure.

Unlike the User and Dev guides, this one does **not** configure intersphinx: no
admin page references the amberstudio Python API, so there is nothing here for the
committed inventory to resolve.  If that ever changes, copy the
``intersphinx_mapping`` block from ``docs/user/conf.py`` verbatim -- the relative
inventory path is the same from every guide's srcdir.
"""

project = "amberscope Admin Guide"
copyright = "2026, Patricio Barletta"
author = "Patricio Barletta"

extensions = ["myst_parser", "sphinx_copybutton"]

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
