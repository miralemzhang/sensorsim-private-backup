"""Simulator agent (batch sampler architecture).

Mechanical Python sampling over engine PARAMETERS.json + minimal LLM
review / filtering / revision. Produces N candidate parameter sets per
invocation (default N=10) instead of a single trace per run.

Pipeline (8 stages):
  1. resolve         — Python — modality/channels → engine
  2. prime_knowledge — LLM    — read global memory, optional web search, append
  3. bank_synth      — LLM    — generate LLM pools for complex engine params
  4. sample          — Python — mechanical sampling over PARAMETERS.json
  5. prune_local     — Python — pool-internal + history dedup
  6. filter_realism  — LLM    — batched realism screen
  7. finalize        — LLM+Py — critic⇄reviser → narrator → post-revise dedup
  8. execute_persist — Python — run engine, save params_history + blackboard
"""
