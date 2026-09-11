"""Single source of truth for the *fixed representative* PPDA clip per dataset,
plus the "MOTION CONTEXT" text that is fed to the batch-sampler agent so its
validators (filter / critic) and narrator judge / describe the sampled B/P/H/E
against the ACTUAL motion the sample will be simulated on — not a schema
placeholder.

Both the agent driver (:mod:`run_agent`) and the generator (:mod:`gen_from_params`,
:mod:`viz_ppda_llm`) resolve their clip through :func:`representative`, so the
motion the agent reviewed is guaranteed identical to the motion generated.

Why a text block and not real param values: the ``wimusim`` PARAMETERS.json locks
``sample_rate`` to 50 Hz, caps ``duration_s`` at 600 s, and only accepts
``motion_activity_id`` 1-33 — so the real 25/30 Hz native rate, multi-hundred-
second clips, and non-REALDISP activities cannot be written into the validated
param dict. They are conveyed as authoritative context instead.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .index import Segment, build_segments
from .loader import list_members, load

# Preferred representative activity per dataset (else first segment of first
# usable member). realdisp is activity-segmented; realworld/mmfit are not.
PREFERRED_LABEL = {"realdisp": "Walking"}


@dataclass
class ClipMeta:
    dataset: str
    member: str
    clip_id: str
    activity_id: int | None
    label: str
    sample_rate: float
    duration_s: float
    n_frames: int

    def to_dict(self) -> dict:
        return asdict(self)


def representative(dataset: str) -> tuple[object, Segment, ClipMeta]:
    """Return ``(pp, segment, meta)`` for the fixed representative clip of a
    dataset. Deterministic: first ``PREFERRED_LABEL`` segment of the first usable
    member, else that member's first segment."""
    for m in list_members(dataset):
        pp = load(m)
        segs = build_segments(pp)
        if not segs:
            continue
        pref = PREFERRED_LABEL.get(dataset)
        seg = None
        if pref:
            seg = next((s for s in segs if s.label == pref), None)
        if seg is None:
            seg = segs[0]
        meta = ClipMeta(
            dataset=dataset,
            member=seg.member,
            clip_id=seg.clip_id,
            activity_id=seg.activity_id,
            label=seg.label,
            sample_rate=float(seg.sample_rate),
            duration_s=float(seg.duration_s),
            n_frames=int(seg.n_frames),
        )
        return pp, seg, meta
    raise RuntimeError(f"no usable segment for {dataset}")


def _activity_line(meta: ClipMeta) -> str:
    """Human-readable activity description for the MOTION CONTEXT.

    realdisp has a real REALDISP activity_id (1-33). realworld carries a real
    activity name (e.g. 'climbingdown'). mmfit's 'label' is only a workout-session
    id (e.g. w00_356) covering many concatenated exercises — describe it honestly
    as a mixed-exercise session rather than pretending it is one named activity."""
    if meta.activity_id is not None:
        return f"- activity: {meta.label!r} (REALDISP activity_id={meta.activity_id})"
    if meta.dataset == "mmfit":
        return ("- activity: a full mmFIT workout SESSION (multiple exercises "
                f"concatenated — squats/lunges/etc.; session id {meta.label!r})")
    return f"- activity: {meta.label!r}"


def _aid_note(meta: ClipMeta) -> str:
    if meta.activity_id is not None:
        return ("Likewise motion_activity_id / duration_s reflect this fixed clip, "
                "not a free choice.")
    return ("NOTE: this dataset has no REALDISP activity_id, so the schema's "
            "motion_activity_id field is a non-applicable placeholder (pinned to a "
            "constant) — ignore it; the TRUE activity is stated above.")


def motion_context_text(meta: ClipMeta) -> str:
    """Authoritative MOTION CONTEXT block appended to the agent's user_query so
    filter / critic / narrator all see the real fixed clip."""
    return (
        "\n\nMOTION CONTEXT (fixed & authoritative — this is the ACTUAL motion "
        "every candidate in this batch is simulated on):\n"
        f"- dataset: {meta.dataset}\n"
        f"{_activity_line(meta)}\n"
        f"- native sample_rate: {meta.sample_rate:.0f} Hz\n"
        f"- full duration: {meta.duration_s:.1f} s ({meta.n_frames} frames, "
        "native length, NOT sliced)\n"
        "This motion is REAL captured human movement (PPDA-fitted Dynamics), so it "
        "is inherently plausible — do NOT reject on the motion itself. Judge the "
        "sampled B/P/H/E (body / placement / hardware / environment) for realism "
        "GIVEN this motion.\n"
        "IMPORTANT placeholder rules (the generator uses the values ABOVE, not the "
        "schema params): (1) sample_rate is locked to 50 Hz in the schema but the "
        f"output is kept at the TRUE native {meta.sample_rate:.0f} Hz with NO "
        "resampling. (2) The generator ALWAYS emits the FULL native clip "
        f"({meta.duration_s:.1f} s, {meta.n_frames} frames) and never slices — "
        f"report {meta.duration_s:.1f} s as the duration regardless of the "
        "duration_s param (which may be schema-capped at 600 s). "
        f"{_aid_note(meta)}"
    )
