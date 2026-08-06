# Dispatcher makefile for the three amberscope Sphinx guides (user, admin, dev).
# Each guide is its own Sphinx project with its own conf.py; this just fans a few
# convenience targets out to `sphinx-build` per guide. CI calls `sphinx-build`
# directly and does not use this file.

SPHINXOPTS  ?=
SPHINXBUILD ?= sphinx-build
BUILDDIR    = build
GUIDES      = user admin dev

.PHONY: help user admin dev all clean

help:
	@echo "Targets:"
	@echo "  make user   - build the User Guide only (does not import amberscope)"
	@echo "  make admin  - build the Admin Guide only (does not import amberscope)"
	@echo "  make dev    - build the Dev Guide (imports amberscope; heavier build)"
	@echo "  make all    - build all three guides"
	@echo "  make clean  - remove docs/build/"

user:
	$(SPHINXBUILD) -b html user "$(BUILDDIR)/user" $(SPHINXOPTS)

admin:
	$(SPHINXBUILD) -b html admin "$(BUILDDIR)/admin" $(SPHINXOPTS)

dev:
	$(SPHINXBUILD) -b html dev "$(BUILDDIR)/dev" $(SPHINXOPTS)

all: user admin dev

clean:
	rm -rf "$(BUILDDIR)"
