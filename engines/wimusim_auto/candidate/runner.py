"""Strict JSON file RPC wrapper for a candidate simulator."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from engine import simulate


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 2
    request_path = Path(argv[1])
    response_path = Path(argv[2])
    request = json.loads(request_path.read_text(encoding="utf-8"))
    if not isinstance(request, dict) or set(request) != {"protocol_version", "params"}:
        raise ValueError("invalid request object")
    if request["protocol_version"] != 1 or not isinstance(request["params"], dict):
        raise ValueError("unsupported protocol or parameter object")
    response = simulate(request["params"])
    if not isinstance(response, dict):
        raise TypeError("simulate must return a JSON object")
    payload = json.dumps(response, sort_keys=True, separators=(",", ":"), allow_nan=False)
    temporary = response_path.with_name(f".{response_path.name}.tmp-{os.getpid()}")
    temporary.write_text(payload, encoding="utf-8")
    os.replace(temporary, response_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
