#
# amberscope documentation build configuration file
#
# This file is execfile()d with the current directory set to the containing dir.
#

import os
from typing import Dict
import sys

sys.path.insert(0, os.path.abspath("../.."))

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx_automodapi.automodapi",
    "sphinx.ext.napoleon",
    "sphinx_copybutton",
    "sphinx_inline_tabs",
    "myst_parser",
    "sphinxcontrib.mermaid",
]

source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}

suppress_warnings = [
    "toc.duplicate_entry",
    "autodoc.duplicate",
]

templates_path = ["_templates"]
exclude_patterns = []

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

# General information about the project.
project = "amberscope"
copyright = "2024, Patricio Barletta"
author = "Patricio Barletta"

language: str = "en"

exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

pygments_style = "sphinx"

todo_include_todos = False

# -- Options for LaTeX output ------------------------------------------

latex_elements: Dict[str, str] = {}
autosummary_generate = True

latex_documents = [
    (
        master_doc,
        "amberscope.tex",
        "amberscope Documentation",
        "Patricio Barletta",
        "manual",
    ),
]

# -- Options for manual page output ------------------------------------

man_pages = [(master_doc, "amberscope", "amberscope Documentation", [author], 1)]

# -- Options for Texinfo output ----------------------------------------

texinfo_documents = [
    (
        master_doc,
        "amberscope",
        "amberscope Documentation",
        author,
        "amberscope",
    ),
]
