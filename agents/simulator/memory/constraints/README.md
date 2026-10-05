# Curated hard constraints (per engine)

One file per engine: `<engine_name>.md` (e.g. `utu_biosignal.md`, `mgipsim.md`).
These files are **written and reviewed by humans**, versioned in git, and never
touched by any agent. They are the only constraint source that is enforced
unconditionally: the pipeline injects the relevant sections into every
filter / critic / reviser prompt under a `Constraint:` heading, ahead of the
LLM-compiled memory, and never drops them for prompt-size budget.

Layout is exactly MEMORY.md's:

    ## Field: <param_name>          # rules about one parameter
    - <rule with numbers/units>  (source: <URL / DOI / standard>)

    ## Coupling: <option or path>   # rules that apply when the option is chosen
    - ...

    ## Global: <topic>              # background facts not tied to one item

`<param_name>` must be a parameter of the engine's PARAMETERS.json and
`<option>` one of its options / item types / cohort paths / boolean gate
names (validated by `tests/simulator/test_curated_constraints.py`).
Every bullet here is treated as HARD: only put in rules whose violation is
physically or physiologically impossible, or that the engine cannot run.
Preferences and "typical" values belong in the LLM memory as `[SOFT]`.

An engine without a file simply has no curated constraints. Files with a dotted
name (e.g. `utu_biosignal.CANDIDATES.md`) are review material and are never loaded.
