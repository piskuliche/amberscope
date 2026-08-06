# S3 Analysis Upload

This page is for configuring and operating amberscope's S3 analysis uploader, for whoever manages the archive infrastructure. It does not cover the architecture of the uploader itself (see the **Dev Guide**) or user-level S3 configuration (see the **User Guide**).

## Overview

`ScopeS3AnalysisBackup` uploads analysis outputs to S3, never trajectories. It subclasses amberstudio's `S3Backup` rather than forking it: the base class already implements per-worknode staging, zstd compression, S3 key naming, creation-script capture, and the `__getstate__`/`__setstate__` dance that nulls the unpicklable boto3 client.

The class name is deliberately new (`ScopeS3AnalysisBackup` rather than re-declaring `S3Backup`). `WorkNodeRegistryMeta` raises on duplicate class names, so re-declaring `S3Backup` in amberscope would crash at import for anyone with both packages installed.

## Two independent guards: why both are required

Two independent guards keep trajectories out of the upload:

1. **A default `artifact_types` allow-list** (`DEFAULT_ANALYSIS_ARTIFACT_TYPES` in `src/amberscope/worknodes/s3analysis.py`), restricted to amberscope's analysis artifacts (contact, salt-bridge, water-bridge, dihedral, watpocket, and report nodes) plus amberstudio's RMSD/RMSF/HBond CSV and `.dat` outputs. This is declarative and follows the same pattern amberstudio's own results uploader uses.

2. **A hard `exclude_suffixes` guard**, default `(".nc", ".dcd", ".rst7", ".parm7")` (line 145 of `src/amberscope/worknodes/s3analysis.py`). The allow-list alone is **not** sufficient: `S3Backup._extract_paths` walks `filepath`, `parent_filepath`, `states`, and `filepaths` recursively. A `.nc` trajectory nested inside a `states` dictionary on an otherwise-analysis artifact would otherwise be picked up and uploaded. The suffix guard is the hard backstop.

Both guards are active: the `artifact_types` allow-list filters first, then the suffix guard filters the results. A file must pass both to be staged.

## `binary_suffixes` is not an exclusion mechanism

The `binary_suffixes` parameter (inherited from amberstudio's `S3Backup`) does **not** exclude files from the upload. It only chooses whether a file is copied raw or archived with `.tar.zst` compression. Setting a suffix in `binary_suffixes` does not prevent its upload; use `exclude_suffixes` for that.

## Manifests: not artifacts, picked from disk

Analysis manifests (`scope-manifest_*.json` sidecar files) are uploaded alongside analysis outputs but are deliberately **not** output artifacts in amberscope's workflow DAG. The reason: every analysis node emits a manifest, and `AnalysisHTMLReport` is a fan-in over all of them, so if manifests were artifacts, amberstudio's `get_output_from_ancestors` guard ("ancestors which output the same artifacts") would fire and the run would fail before the report starts. Teaching the platform about an amberscope-specific exemption would be the wrong direction for a downstream package.

The solution is simple: keep the manifest off the graph entirely. Nothing downstream consumes it in Python, and `amberscope.analysis.load.discover` reads it from the filesystem. The S3 uploader picks up manifests by globbing the disk in `_sibling_manifests` (line 241 of `src/amberscope/worknodes/s3analysis.py`), which finds any `scope-manifest_*.json` file beside an analysis output that was already collected. This ensures manifests are uploaded together with their analysis without creating a false workflow dependency.

## Optional `aws` extra and boto3

`boto3` is optional (the `aws` extra of `pyproject.toml`). `ScopeS3AnalysisBackup` is imported under `try/except ImportError` following amberstudio's own pattern (lines 77–82 of `src/amberscope/worknodes/s3analysis.py`). When the import fails, the class still exists (built on a stub base), but constructing it raises an `ImportError` naming the extra to install. `build_s3_analysis_node` centralizes that guard for every caller.

Unpickling skips `__init__`, so the dependency check has to run in both `__init__` (line 199) and `_run` (line 211) to cover a pickled pipeline that was serialized with boto3 present but deserialized in an environment where it is not.

## Configuring the uploader

An operator turns on the S3 uploader by passing an `s3_analysis_url` parameter to amberscope's analysis flows. The URL is a destination `s3://bucket/prefix/` (e.g., `s3://my-results-bucket/amberscope-runs/`). The S3 key layout is inherited from amberstudio's `S3Backup`: per-worknode staging directories are created under the prefix, files are optionally compressed to `.tar.zst`, and each upload includes a creation script capturing the exact worknode command-line that produced it.

See amberstudio's `S3Backup` documentation and the relevant analysis flow definitions in amberscope for the complete key naming scheme and upload mechanics.
