"""Data saving tools — save processed signals with FAIR-compliant provenance."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


class SaveProcessedTool(Tool):
    """Save processed simulation data with full provenance metadata."""

    name = "save_processed"
    description = "Save processed simulation data to .npz file with modification history and FAIR-compliant metadata"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "output_path": {"type": "string", "description": "Output file path (.npz)"},
                "include_original": {"type": "boolean", "description": "Include original unmodified signals (default: true)"},
                "format": {"type": "string", "enum": ["npz", "json", "both"], "description": "Output format (default: npz)"},
            },
            "required": ["output_path"],
        }

    async def execute(self, output_path: str, include_original: bool = True, format: str = "npz", **_: Any) -> str:
        signals = self._store.get("signals", {})
        if not signals:
            return "Error: No data loaded. Use load_simulation first."

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        results = []

        if format in ("npz", "both"):
            npz_path = out.with_suffix(".npz") if not str(out).endswith(".npz") else out
            self._save_npz(npz_path, include_original)
            results.append(f"Saved NPZ: {npz_path}")

        if format in ("json", "both"):
            json_path = out.with_suffix(".json") if not str(out).endswith(".json") else out
            self._save_json(json_path, include_original)
            results.append(f"Saved JSON: {json_path}")

        # Store the actual path where the file was written (suffix may differ from input)
        if format == "npz":
            self._store["last_saved_path"] = str(out.with_suffix(".npz"))
        elif format == "json":
            self._store["last_saved_path"] = str(out.with_suffix(".json"))
        else:  # "both" — prefer json as the canonical path
            self._store["last_saved_path"] = str(out.with_suffix(".json"))

        # Summary
        n_signals = len(signals)
        n_mods = len(self._store.get("modification_log", []))

        return (
            "\n".join(results) + "\n"
            f"  Signals saved: {n_signals}\n"
            f"  Modifications logged: {n_mods}\n"
            f"  Include original: {include_original}"
        )

    def _save_npz(self, path: Path, include_original: bool) -> None:
        save_dict: dict[str, Any] = {}

        # Modified signals
        for name, arr in self._store.get("signals", {}).items():
            if isinstance(arr, np.ndarray):
                save_dict[name] = arr

        # Original signals (if available and requested)
        if include_original:
            originals = self._store.get("original_signals", {})
            for name, arr in originals.items():
                if isinstance(arr, np.ndarray):
                    save_dict[f"original_{name}"] = arr

        # Preserve time array independently
        time_arr = self._store.get("time")
        if time_arr is not None and isinstance(time_arr, np.ndarray):
            save_dict["time"] = time_arr

        # Metadata as JSON strings stored in arrays
        mod_log = self._store.get("modification_log", [])
        save_dict["modification_log"] = np.array(json.dumps(mod_log, default=str))

        sim_config = self._store.get("metadata", {})
        save_dict["simulation_config"] = np.array(json.dumps(sim_config, default=str))

        provenance = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent_version": "1.0.0",
            "source_file": self._store.get("source_path", "unknown"),
            "numpy_version": np.__version__,
        }
        try:
            import scipy
            provenance["scipy_version"] = scipy.__version__
        except ImportError:
            pass
        save_dict["provenance"] = np.array(json.dumps(provenance))

        np.savez_compressed(str(path), **save_dict)

    def _save_json(self, path: Path, include_original: bool) -> None:
        # Preserve time_s independently (consistent with engine save_json format)
        time_arr = self._store.get("time")
        time_s_list = time_arr.tolist() if isinstance(time_arr, np.ndarray) else []

        output: dict[str, Any] = {
            "results": {
                "time_s": time_s_list,
                "signals": {},
            },
            "provenance": {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "agent_version": "1.0.0",
                "source_file": self._store.get("source_path", "unknown"),
            },
            "modification_log": self._store.get("modification_log", []),
            "simulation_config": self._store.get("metadata", {}),
        }

        for name, arr in self._store.get("signals", {}).items():
            if isinstance(arr, np.ndarray):
                output["results"]["signals"][name] = arr.tolist()

        if include_original:
            output["original_signals"] = {}
            for name, arr in self._store.get("original_signals", {}).items():
                if isinstance(arr, np.ndarray):
                    output["original_signals"][name] = {
                        "values": arr.tolist(),
                        "shape": list(arr.shape),
                        "dtype": str(arr.dtype),
                    }

        with open(str(path), "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, default=str)


class ExportReportTool(Tool):
    """Generate a realism assessment report."""

    name = "export_report"
    description = "Generate a markdown realism assessment report of the processing"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "output_path": {"type": "string", "description": "Output path for .md report"},
            },
            "required": ["output_path"],
        }

    async def execute(self, output_path: str, **_: Any) -> str:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            "# Post-Simulation Processing Report",
            "",
            f"**Generated:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
            f"**Source file:** {self._store.get('source_path', 'unknown')}",
            "",
            "## Signals Processed",
            "",
        ]

        signals = self._store.get("signals", {})
        for name, arr in sorted(signals.items()):
            if isinstance(arr, np.ndarray):
                lines.append(f"- **{name}**: shape={arr.shape}, dtype={arr.dtype}")
                if np.issubdtype(arr.dtype, np.number) and arr.size > 0:
                    lines.append(f"  - Range: [{arr.min():.4f}, {arr.max():.4f}], Mean: {arr.mean():.4f}, Std: {arr.std():.4f}")
            lines.append("")

        lines.extend(["", "## Modifications Applied", ""])

        mod_log = self._store.get("modification_log", [])
        if mod_log:
            for i, entry in enumerate(mod_log, 1):
                lines.append(f"{i}. **{entry.get('tool', 'unknown')}**: {entry.get('summary', '')}")
                params = entry.get("parameters", {})
                if params:
                    lines.append(f"   - Parameters: {json.dumps(params, default=str)}")
                if "random_seed" in entry:
                    lines.append(f"   - Random seed: {entry['random_seed']}")
                lines.append(f"   - Timestamp: {entry.get('timestamp', '')}")
                lines.append("")
        else:
            lines.append("No modifications applied.")

        lines.extend([
            "",
            "## Metadata",
            "",
        ])

        meta = self._store.get("metadata", {})
        if meta:
            lines.append(f"```json\n{json.dumps(meta, indent=2, default=str)}\n```")

        report = "\n".join(lines)
        out.write_text(report, encoding="utf-8")

        return f"Report saved to {out} ({len(lines)} lines, {len(mod_log)} modifications documented)"
