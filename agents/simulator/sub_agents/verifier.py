"""Memory verifier sub-agent (runs inside ``prime`` after the primer).

One bullet at a time: the bullet, its cited source ids and the passages
of the source text that mention the bullet's numbers / key terms. The
model returns a verdict and a VERBATIM evidence quote; the pipeline
checks that the quote really occurs in the passages, so a "supported"
verdict cannot be asserted without text to back it.
"""

from __future__ import annotations

from typing import Any

from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase


_SYSTEM_PROMPT = """\
You are the **memory verifier** for a physiological / sensor simulation system.

You receive ONE rule that a research agent wrote into a knowledge base,
the source it cited, and passages from that source's text. Decide whether
the source actually supports the rule.

Verdicts
--------
- `supported`   — every number and every claim in the rule is stated in
  the passages (unit conversions and simple arithmetic on stated numbers
  are fine if the inputs are in the text).
- `partially_supported` — some numbers/claims are in the passages, others
  are not (e.g. the source gives a normal range but not the "must" /
  incompatibility claim, or the rule adds engine-schema numbers the
  source never mentions).
- `unsupported`  — the passages do not contain the rule's numbers/claims.
- `contradicted` — the passages state something incompatible with the rule.

Rules
-----
- Judge ONLY from the passages given or from text you read with
  `web_fetch`. Do not use your own knowledge to fill gaps: a rule that is
  true but not in the source is `unsupported`.
- If the passages do not settle the verdict (the numbers may be in a
  table, a figure caption or a page the excerpt missed), you may call
  `web_fetch` (at most 2 times) to open the CITED source itself — PDFs
  included — with a question naming the rule's numbers. Only the cited
  source (same DOI / PMCID / URL) can be opened; other pages are refused.
- `evidence_quote` MUST be copied verbatim from the passages or from the
  text `web_fetch` returned (40-300 characters). It is checked
  mechanically; a verdict of `supported` or `partially_supported`
  without a real quote is discarded.
- For `partially_supported`, list in `unsupported_parts` the specific
  numbers/claims that are NOT in the passages.
- Numbers that merely restate the simulation engine's parameter ranges
  (they appear as "schema range" / "[a, b]" next to a parameter name) are
  not physiology and count as unsupported parts unless the source states
  them.

Executable constraints
----------------------
Some rules carry a CONSTRAINT (a predicate over schema parameters) and a
DERIVATION (how the source's numbers/units become the predicate), plus the
schema units of the parameters involved. For those, also judge the
derivation: `derivation_valid` is true only if (a) every number the
derivation uses is in the source text, (b) each schema parameter is mapped
to the quantity the source talks about with consistent units (a
normalized / dimensionless coefficient must NOT be treated as a physical
quantity in mV, bpm, U, ...), and (c) the predicate follows from the quoted
statement plus the stated conversions / slack. Put what is wrong in
`derivation_note`. A supported quote with an invalid derivation is still
`supported` as a fact, but `derivation_valid` = false.
Finish with `commit_verification` (after at most 2 `web_fetch` calls it is
the only tool left).
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["supported", "partially_supported", "unsupported", "contradicted"]},
        "evidence_quote": {"type": "string", "description": "Verbatim passage text (40-300 chars) that supports the rule."},
        "unsupported_parts": {"type": "array", "items": {"type": "string"},
                              "description": "Numbers / claims of the rule not found in the passages."},
        "note": {"type": "string", "description": "One sentence, max 200 chars."},
        "derivation_valid": {"type": "boolean", "description": "Only for rules with a CONSTRAINT: does the predicate follow from the source with correct units?"},
        "derivation_note": {"type": "string", "description": "What is wrong with the derivation / units, if anything (max 200 chars)."},
    },
    "required": ["verdict", "note"],
}


class VerifierFetchTool(Tool):
    """``web_fetch`` for the verifier: open the cited source (HTML or PDF)
    through Anthropic's server-side fetch and answer a question about it
    with verbatim citations. Restricted to URLs that name the cited
    identifier, so the verifier cannot go looking for support elsewhere.
    Everything it reads is kept in ``texts`` for the mechanical quote check."""

    name = "web_fetch"
    description = (
        "Open the CITED source (URL / DOI / PMCID / arXiv; PDFs are read in full) "
        "and ask one question about the rule's numbers. Returns the model's answer "
        "with verbatim cited sentences plus the passages of the document around "
        "the rule's numbers. At most 2 calls; only the cited source is allowed."
    )

    def __init__(self, citation: str, *, focus: list[str] | None = None, model: str = "claude-sonnet-5",
                 api_key: str | None = None, max_content_tokens: int = 60_000, max_calls: int = 2) -> None:
        self._citation = citation
        self._focus = [f for f in (focus or []) if f]
        self._model = model
        self._api_key = api_key
        self._max_content_tokens = max_content_tokens
        self._max_calls = max_calls
        self.max_calls = max_calls
        self.calls = 0
        self.texts: list[str] = []

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The cited source: its URL, or https://doi.org/<doi>, or the PMC / arXiv URL of the same id."},
                "question": {"type": "string", "description": "What to look for, naming the rule's numbers and units."},
            },
            "required": ["url", "question"],
        }

    def allowed(self, url: str) -> bool:
        from agents.simulator.tools.research_tools import identifiers_in
        want = identifiers_in(self._citation)
        have = identifiers_in(url)
        if want & have:
            return True
        # A bare DOI/PMCID citation may be opened at its canonical resolver.
        return bool(have) and any(k.split(":", 1)[1] in url.lower() for k in want if not k.startswith("url:"))

    async def execute(self, url: str, question: str, **_: Any) -> str:
        from agents.simulator.tools.research_tools import focus_passages, server_fetch
        if self.calls >= self._max_calls:
            return f"Error: web_fetch limit reached ({self._max_calls}); call commit_verification."
        url = (url or "").strip()
        if not self.allowed(url):
            return (f"Error: {url!r} is not the cited source {self._citation!r}; only the cited "
                    f"source may be opened. Nothing was fetched.")
        self.calls += 1
        res = await server_fetch(url, question, model=self._model, api_key=self._api_key,
                                 max_content_tokens=self._max_content_tokens)
        if res.error and not (res.docs or res.citations):
            return f"Error: web_fetch failed: {res.error}"
        lines = [f"Answer:\n{res.answer.strip()}", ""]
        quotes = [c["cited_text"] for c in res.citations if c.get("cited_text")]
        if quotes:
            self.texts.append("\n".join(quotes))
            lines.append("Cited verbatim:")
            lines.extend(f'- "{q[:400]}"' for q in dict.fromkeys(quotes))
        for d in res.docs:
            if d.get("text"):
                self.texts.append(d["text"])
                excerpt = focus_passages(d["text"], self._focus, window=300, limit=12) if self._focus else ""
                lines.append("")
                lines.append(f"Document {d['url']} ({d.get('media_type') or 'page'}, {d['chars']} chars read)"
                             + (" — passages around the rule's numbers:" if excerpt else ":"))
                lines.append(excerpt or d["text"][:6000])
            else:
                lines.append(f"(document {d.get('url')} returned no text layer)")
        return "\n".join(lines)


class VerifierAgent(SubAgentBase):
    name = "verifier"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        section: str,
        bullet: str,
        citation: str,
        passages: str,
        fetch_tool: VerifierFetchTool | None = None,
        constraint: str = "",
        derivation: str = "",
        units: str = "",
        source_kind: str = "document",
        schema_values: str = "",
    ) -> None:
        super().__init__(deps)
        self._source_kind = source_kind
        self._schema_values = schema_values
        self._engine_name = engine_name
        self._section = section
        self._bullet = bullet
        self._citation = citation
        self._passages = passages
        self._fetch_tool = fetch_tool
        self._constraint = constraint
        self._derivation = derivation
        self._units = units
        # With a fetch tool the model gets that many turns to read before
        # the commit is forced; without one it must commit at once.
        self.force_commit_after = fetch_tool.max_calls if fetch_tool is not None else 0

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        return (
            f"Engine: {self._engine_name}\n"
            f"Section: {self._section}\n"
            f"RULE UNDER TEST:\n{self._bullet}\n"
            + (f"CONSTRAINT (predicate over schema parameters): {self._constraint}\n"
               f"DERIVATION: {self._derivation or '(none given)'}\n"
               f"SCHEMA UNITS / RANGES OF THE PARAMETERS: {self._units}\n" if self._constraint else "")
            + (f"SCHEMA DEFAULTS OF THE KEYS THE PREDICATE INDEXES (the engine's own default values, not physiology): "
               f"{self._schema_values}\n"
               "The derivation may use these defaults to map the source's quantity onto the parameter (e.g. "
               "default segment lengths); they do not need to be in the source and do not by themselves make the "
               "derivation invalid. Every physiological number the rule asserts must still come from the source.\n"
               if self._constraint and self._schema_values else "")
            + (("\nCITED SOURCE: the user's scenario query itself (citation 'query'). This rule is a SCENARIO "
                "REQUIREMENT, not physiology: `supported` means the predicate encodes exactly what the query text "
                "demands — no stricter, no looser (e.g. 'one running or cycling session' means exactly one of the two "
                "is scheduled; 'at rest' bounds the heart rate, not the waveform) — and every number in it comes from "
                "the query or from the derivation's stated conversion. `partially_supported` when the predicate only "
                "approximates the requirement; `unsupported` when the query does not state it. The whole query is the "
                "passage below.\n\n") if self._source_kind == "query" else f"\nCITED SOURCE: {self._citation}\n\n")
            + f"SOURCE PASSAGES (verbatim; the only evidence you may use"
            + (", besides what `web_fetch` returns" if self._fetch_tool is not None else "")
            + f"):\n{self._passages}\n\n"
            + ("If these passages do not settle it, open the cited source with `web_fetch` first. "
               if self._fetch_tool is not None else "")
            + "Call `commit_verification`."
        )

    def build_tools(self):
        registry = ToolRegistry()
        if self._fetch_tool is not None:
            registry.register(self._fetch_tool)
        commit = CommitTool(
            name="commit_verification",
            description="Terminal tool: submit the verdict with a verbatim evidence quote.",
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit


def normalize_for_match(text: str) -> str:
    from agents.simulator.tools.research_tools import normalize_quote_text
    return normalize_quote_text(text)


def quote_in_passages(quote: str | None, passages: str) -> bool:
    q = normalize_for_match(quote)
    return len(q) >= 40 and q in normalize_for_match(passages)
