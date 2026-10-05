"""Vendored copy of UTU Health Research ``framework_for_synthetic_biosignals``.

Upstream : https://github.com/UTU-Health-Research/framework_for_synthetic_biosignals
Commit   : 020298e2c76b126d60901a26bbda2030cc5315a2 (2026-05-22, "run tutorial")
License  : MIT, Copyright (c) 2026 Katri Karhinoja (see LICENSE.txt in this directory)
Paper    : Karhinoja et al., "A flexible framework for generating synthetic
           electrocardiograms and photoplethysmograms", arXiv:2408.16291v1

This package is byte-identical to upstream except for the minimal patches marked
``# PATCHED 2026-09-11:`` inside the source files. See ../PROVENANCE.md for the
per-line patch table, SHA-256 digests, and the list of known upstream behaviours
that are deliberately kept as delivered.

Patches (only these four kinds):
  (a) CWD-relative ``./measurements/*.csv`` -> path relative to this package
  (b) PhysioNet download of MIT-BIH NSTDB ``bw``/``ma`` on every NoiseGenerator
      construction -> read from ``../nstdb/`` with an in-process per-fs cache
  (c) flat top-level imports (``import utils``) -> package-relative imports
  (d) removal of an unused ``import matplotlib.pyplot`` line

Nothing else in the upstream logic was changed. The engine wrapper lives in
``../engine.py``; the upstream tutorial notebook is not vendored.
"""
