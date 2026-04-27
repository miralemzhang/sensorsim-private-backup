"""Sub-agents for the simulator multi-agent architecture (rev 2).

Phase 0 ships only ``_SYSTEM_PROMPT`` constants in each module. Phase 4 adds
the runnable ``SubAgentBase`` subclasses. Until then these files are
import-safe prompt carriers — importing them has no side effects beyond
pulling a few strings into memory.
"""
