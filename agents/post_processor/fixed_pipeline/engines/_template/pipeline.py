"""Starting-point pipeline for a new virtual engine. Copy and edit.

The example below shows the shape of a recipe; the steps are illustrative
(an ECG-ish chain) and disabled so the template is a harmless no-op until a
real author fills it in. Replace ``target_signal_types`` and ``build_steps``
with whatever the new engine's signals actually need.
"""

from __future__ import annotations

from agents.post_processor.fixed_pipeline.core.base import FixedPipeline, Step


class TemplatePipeline(FixedPipeline):
    engine = "_template"
    description = "Copy-me template for a new virtual-engine fixed pipeline."
    # e.g. ("ecg",) or ("heart_rate", "blood_pressure", "spo2", "respiration")
    target_signal_types = ()

    def build_steps(self) -> list[Step]:
        # Return an ordered list of Step(...) using transforms from
        # core.transforms.TRANSFORMS. Example (disabled placeholders):
        return [
            # Step(name="baseline_wander", signal_type="ecg",
            #      params={"amplitude": 0.1, "resp_freq": 0.2}, enabled=False),
            # Step(name="gaussian", signal_type="ecg",
            #      params={"snr_db": 30.0}, enabled=False),
        ]
