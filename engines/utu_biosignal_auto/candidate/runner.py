#!/usr/bin/env python3
"""
runner.py -- File RPC entry point for the candidate UTU biosignal simulator.

Usage (PROTOCOL.md):
    python runner.py REQUEST.json RESPONSE.json

REQUEST.json  : a JSON object with (partial) parameter overrides; missing fields fall
                back to engine.DEFAULTS (the documented default mechanism).  An empty
                object {} reproduces DEFAULT_REQUEST.json's default single-lead ECG.
RESPONSE.json : the JSON-serialised result of engine.generate(request).

Determinism: thread counts are pinned to 1 (per RUNTIME.json) BEFORE importing numpy,
and the RNG seed is taken from the request (DEFAULTS['seed']).  PYTHONHASHSEED is set by
the frozen runtime; nothing here depends on hash ordering for numerics.
"""

import os
# Pin BLAS/thread env before numpy is imported (matches RUNTIME.json environment).
for _k, _v in (("MKL_NUM_THREADS", "1"), ("OMP_NUM_THREADS", "1"),
               ("OPENBLAS_NUM_THREADS", "1"), ("NUMEXPR_NUM_THREADS", "1"),
               ("PYTHONHASHSEED", "0")):
    os.environ.setdefault(_k, _v)

import sys
import json

import engine


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("usage: python runner.py REQUEST.json RESPONSE.json\n")
        return 2
    req_path, resp_path = argv[1], argv[2]

    with open(req_path, "r") as fh:
        request = json.load(fh)
    if request is None:
        request = {}
    if not isinstance(request, dict):
        sys.stderr.write("REQUEST.json must be a JSON object\n")
        return 2

    response = engine.generate(request)

    with open(resp_path, "w") as fh:
        json.dump(response, fh)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
