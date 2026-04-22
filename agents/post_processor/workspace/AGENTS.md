# SensorSim Post-Processor — Multi-Agent Architecture (rev 3)

This workspace hosts an **LLM Orchestrator + 5 specialized sub-agents** pipeline
that refines simulated physiological and ambient-sensor signals toward
real-world realism.

## Sub-agents

| Agent          | Role                                                         |
|----------------|--------------------------------------------------------------|
| Orchestrator   | Reads the Blackboard and dispatches one sub-agent at a time. |
| Profiler       | Loads the input file; computes Fact-Sheet baseline per channel. |
| Diagnostician  | Compares against real-world references; emits a ranked deficiency list. |
| Modifier       | Applies ONE targeted modification per dispatch.              |
| Validator      | Adversarial audit of modifications; GOOD / IMPROVE_MORE / FAIL. |
| Reporter       | Saves processed signals; exports the realism report.         |

## Shared state

- **Blackboard** (`workspace/runs/{run_id}/blackboard.json`) — pydantic-typed
  slots for each sub-agent's commit.
- **SignalStore** (`workspace/runs/{run_id}/signals.npz` + `signals_original.npz`)
  — numpy-sibling for the raw arrays (never JSON-serialised).
- **Session** (`workspace/sessions/{key}.jsonl`) — shared conversation log,
  tagged per sub-agent.
- **`workspace/memory/MEMORY.md` + `HISTORY.md`** — cross-run persistent memory.

## Legacy path

During Phase 0–5 the single-agent loop remains available via
`architecture: legacy` in `config.yaml`. Its bootstrap file is
[`AGENTS_LEGACY.md`](./AGENTS_LEGACY.md). Both files are removed in Phase 6.

See `plans/post_processor_multi_agent_refactor_plan.md` for the design.
