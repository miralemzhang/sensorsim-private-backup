"""Render the simulator's conceptual workflow as editable SVG, PDF and PNG.

Run: python figures/simulator_workflow.py
Requires CairoSVG. Coordinates and typography intentionally stay explicit so
the figure can be adjusted without Graphviz or a running simulator.
"""

from html import escape
from pathlib import Path

import cairosvg


OUT = Path(__file__).resolve().parent
INK = "#203444"
MUTED = "#62717C"
LINE = "#BCC8D0"
BLUE = "#36658A"
TEAL = "#207B73"
parts = []


def text(x, y, value, size=18, color=INK, weight=400, anchor="middle"):
    parts.append(
        f'<text x="{x}" y="{y}" text-anchor="{anchor}" '
        f'font-size="{size}" font-weight="{weight}" fill="{color}">'
        f'{escape(value)}</text>'
    )


def path(d, color=LINE, width=1.5, arrow=False):
    marker = ' marker-end="url(#arrow)"' if arrow else ""
    parts.append(
        f'<path d="{d}" fill="none" stroke="{color}" '
        f'stroke-width="{width}" stroke-linecap="round" '
        f'stroke-linejoin="round"{marker}/>'
    )


def rect(x, y, w, h, fill="white", stroke=LINE, radius=6):
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" '
        f'rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="1.25"/>'
    )


def render():
    parts.clear()
    parts.append('''<svg xmlns="http://www.w3.org/2000/svg" width="1680" height="450"
      viewBox="0 0 1680 450" role="img" aria-labelledby="title desc">
      <title id="title">Simulator agent workflow</title>
      <desc id="desc">A text request and modality select an engine. The primer
      prepares domain knowledge; an optional parameter bank supports batch
      sampling. Candidates are deduplicated and screened for realism. A critic
      and reviser refine each surviving parameter set, followed by validation,
      deduplication and narration. The selected simulation engine generates
      synthetic sensor signals. Domain memory, parameter history and a batch
      blackboard support the workflow. Waveforms are schematic.</desc>
      <defs><marker id="arrow" markerWidth="7" markerHeight="7"
      refX="6" refY="3.5" orient="auto" markerUnits="userSpaceOnUse">
      <path d="M0 0 L6 3.5 L0 7" fill="none" stroke="#62717C"
      stroke-width="1.35"/></marker></defs>
      <rect width="1680" height="450" fill="white"/>
      <g font-family="Nimbus Sans, Arial, Helvetica, sans-serif">''')

    text(44, 52, "Simulator agent", 30, weight=600, anchor="start")
    text(44, 84, "From a text request to synthetic sensor signals", 19,
         MUTED, anchor="start")

    xs = [208, 446, 684, 922, 1160]
    titles = ["Ground knowledge", "Sample candidates", "Screen candidates",
              "Refine scenarios", "Run simulation"]
    for i, (x, title) in enumerate(zip(xs, titles)):
        color = TEAL if i == 4 else BLUE
        rect(x, 146, 210, 198, "#F3F9F8" if i == 4 else "#F7F9FB")
        text(x + 17, 173, f"0{i + 1}", 13, color, 600, "start")
        text(x + 105, 201, title, 20, INK, 600)
        if i < 4:
            path(f"M{x + 216} 245 H{xs[i + 1] - 7}", MUTED, arrow=True)

    # Input: a request, not a narrative synthesized before parameter selection.
    path("M80 159 H111 L124 172 V204 H80 Z", BLUE, 1.6)
    path("M111 159 V172 H124 M89 182 H113 M89 191 H108", BLUE, 1.4)
    text(103, 236, "Text request", 20, weight=600)
    text(103, 263, "+ modality", 17, MUTED)
    path("M168 245 H200", MUTED, arrow=True)

    text(313, 239, "Select engine", 17)
    text(313, 269, "Schema + literature", 17)
    text(313, 316, "Primer", 14, BLUE)

    text(551, 239, "Parameter bank", 17)
    text(551, 269, "Batch sampling", 17)
    text(551, 316, "BankSynth + Python", 14, BLUE)

    text(789, 239, "Deduplicate", 17)
    text(789, 269, "Check realism", 17)
    text(789, 316, "Python + Filter", 14, BLUE)

    # The only expanded control structure: bounded critic/reviser feedback.
    text(961, 239, "Critic", 16, BLUE, 600)
    text(1090, 239, "Reviser", 16, BLUE, 600)
    path("M986 229 H1054", MUTED, 1.2, arrow=True)
    path("M1054 245 H986", MUTED, 1.2, arrow=True)
    path("M961 250 V265 H1027 V276", MUTED, 1.2, arrow=True)
    text(984, 261, "pass", 11, MUTED, anchor="start")
    text(1027, 291, "Validate + deduplicate", 15)
    path("M1027 297 V305", MUTED, 1.2, arrow=True)
    text(1027, 327, "Narrator", 16, BLUE)

    text(1265, 239, "Final parameters", 17)
    path("M1265 249 V263", MUTED, 1.2, arrow=True)
    text(1265, 285, "Simulation engine", 18, TEAL, 600)
    text(1265, 316, "Execute + save", 14, TEAL)

    path("M1378 245 H1420", MUTED, arrow=True)
    # Schematic traces are illustrative, not measured or simulated results.
    path("M1455 175 H1472 L1478 169 L1484 180 L1490 151 L1496 188 "
         "L1502 175 H1517 L1528 168 L1539 175 H1566", TEAL, 1.8)
    path("M1455 200 C1470 201 1475 181 1488 185 S1505 208 1521 199 "
         "S1540 183 1566 198", TEAL, 1.8)
    text(1512, 240, "Synthetic", 21, TEAL, 600)
    text(1512, 269, "sensor signals", 21, TEAL, 600)
    text(1512, 307, "+ parameters & narrative", 15, MUTED)

    path("M208 377 H1370", "#DDE4E9", 1)
    text(789, 407, "Shared state: domain memory · parameter history · batch blackboard",
         15, MUTED)
    parts.append("</g></svg>")
    svg = "\n".join(parts).encode("utf-8")
    stem = OUT / "simulator_workflow"
    stem.with_suffix(".svg").write_bytes(svg)
    cairosvg.svg2pdf(bytestring=svg, write_to=str(stem.with_suffix(".pdf")))
    cairosvg.svg2png(bytestring=svg, write_to=str(stem.with_suffix(".png")),
                    output_width=5040, output_height=1350)
    print(f"Wrote SVG, PDF and PNG to {OUT}")


if __name__ == "__main__":
    render()
