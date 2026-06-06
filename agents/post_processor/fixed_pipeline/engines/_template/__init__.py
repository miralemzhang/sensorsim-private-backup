"""Template engine package — copy this to add a new virtual engine.

This package is NOT registered in ``registry.ENGINE_PIPELINES``; it exists
only as a starting point. To add a real engine ``foo``:

  1. ``cp -r engines/_template engines/foo``
  2. Rename the class in ``pipeline.py`` (e.g. ``FooVitalsPipeline``), set
     ``engine``/``description``/``target_signal_types``, and fill in
     ``build_steps`` with the transforms relevant to that engine's signals.
  3. Register it in ``registry.py``:
        from agents.post_processor.fixed_pipeline.engines.foo import FooVitalsPipeline
        ENGINE_PIPELINES["foo"] = FooVitalsPipeline
  4. (optional) extend ``registry.detect_engine`` so the CLI auto-routes
     ``foo`` output files.

If ``foo`` produces a signal type with no transform yet, add the transform
adapter in ``core/transforms.py`` (wrap the upstream signal_modifier method)
rather than re-implementing the math.
"""

from agents.post_processor.fixed_pipeline.engines._template.pipeline import TemplatePipeline

__all__ = ["TemplatePipeline"]
