# Simulator agent workflow

An intentionally compressed view of the current `agents/simulator/` implementation.
SVG is editable vector artwork; PDF is for papers; PNG is a 3× preview (5040 × 1350).
Regenerate with `python figures/simulator_workflow.py` (requires CairoSVG).

| Figure block | Implementation stages | Source |
| --- | --- | --- |
| Ground knowledge | 1. Resolve engine; 2. Prime domain knowledge | `pipeline/resolve.py`, `pipeline/prime_knowledge.py` |
| Sample candidates | 3. Synthesize parameter bank; 4. Sample and validate candidates | `pipeline/bank_synth.py`, `pipeline/sample.py` |
| Screen candidates | 5. Deduplicate against batch and history; 6. Filter realism | `pipeline/prune.py`, `pipeline/filter.py` |
| Refine scenarios | 7. Critic/reviser loop, validation, deduplication, then narration | `pipeline/finalize.py` |
| Run simulation | 8. Execute engine and persist output/history | `pipeline/execute.py` |

Paths in the table are relative to `agents/simulator/`; execution order is defined
in `orchestrator.py`. Figure numbers identify conceptual blocks, not code stages.
The parameter bank is skipped for engines without bank targets. Revision is
bounded; rejected or failed candidates do not reach engine execution. Narration
follows finalized parameters, and a narrator failure can yield an empty narrative.
The figure omits failure branches, engine-specific checks, and concurrency details.

Signals are saved by the engine; narratives and candidate state are retained in
the batch blackboard. Parameter history stores parameters and output references,
not narratives. Domain memory supports the reasoning agents, while parameter
history supports deduplication. The footer names these stores without implying
that every stage reads all of them. The output waveform is schematic.

Suggested caption: **Simulator agent workflow.** A text request and sensor
modality guide engine selection and knowledge preparation. Schema-based batch
sampling generates candidate parameter sets, which are deduplicated, screened,
and refined through a critic–reviser loop. Accepted parameters receive a scenario
narrative and drive the selected engine to produce synthetic sensor signals.
