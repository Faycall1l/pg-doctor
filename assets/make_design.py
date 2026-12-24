"""Draw assets/design.svg, the system design figure. Usage: python3 assets/make_design.py"""

from pathlib import Path

INK, PANEL, EDGE = "#1d2330", "#d3d9ea", "#7d86a3"
BLUE, GREEN, YELLOW, RED, GREY = "#9fb3d9", "#a9c9a4", "#f0cf85", "#d99a9a", "#d2d2d2"
OK, AMBER = "#4f8a4b", "#e5ae45"
out: list[str] = []


def add(*parts: str) -> None:
    out.extend(parts)


def text(x, y, lines, size=17, bold=False, color=INK, anchor="middle"):
    weight = ' font-weight="700"' if bold else ""
    for i, line in enumerate(lines if isinstance(lines, list) else [lines]):
        add(f'<text x="{x}" y="{y + i * size * 1.22:.1f}" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}"{weight}>{line}</text>')


def panel(x, y, w, h, title, fill=PANEL):
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" fill="{fill}" '
        f'stroke="{EDGE}" stroke-width="2.5"/>')
    text(x + w / 2, y + 36, title, 20, bold=True)


def doc(cx, y, fill, stroke=INK, mark=""):
    x = cx - 27
    add(f'<path d="M{x + 6} {y}H{x + 37}L{x + 54} {y + 17}V{y + 62}a6 6 0 0 1-6 6H{x + 6}'
        f'a6 6 0 0 1-6-6V{y + 6}a6 6 0 0 1 6-6Z" fill="{fill}" stroke="{stroke}" stroke-width="2.5"/>',
        f'<path d="M{x + 37} {y}V{y + 17}H{x + 54}" fill="none" stroke="{stroke}" stroke-width="2.5"/>')
    if mark:
        add(f'<path d="{mark}" transform="translate({cx} {y + 42})" fill="none" stroke="{stroke}" '
            'stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>')
    else:
        add(f'<path d="M{x + 11} {y + 28}h32M{x + 11} {y + 38}h32M{x + 11} {y + 48}h22" '
            f'stroke="{stroke}" stroke-width="2.5"/>')


def arrow(points, color=INK, width=4):
    (x0, y0), (x1, y1) = points[-2], points[-1]
    dx, dy = (x1 > x0) - (x1 < x0), (y1 > y0) - (y1 < y0)
    head = 4 + width * 2
    body = [*points[:-1], (x1 - dx * head, y1 - dy * head)]
    add(f'<path d="M{"L".join(f"{a} {b}" for a, b in body)}" fill="none" stroke="{color}" '
        f'stroke-width="{width}" stroke-linejoin="round"/>')
    half = 2 + width * 1.4
    bx, by = body[-1]
    add(f'<path d="M{x1} {y1}L{bx - dy * half} {by - dx * half}L{bx + dy * half} {by + dx * half}Z" '
        f'fill="{color}"/>')


def step(x, y, w, title, detail, model=False):
    add(f'<rect x="{x}" y="{y}" width="{w}" height="78" rx="12" fill="#fff" stroke="{EDGE}" stroke-width="2"/>')
    text(x + w / 2, y + 31, title, 17, bold=True)
    text(x + w / 2, y + 56, detail, 15)
    if model:
        robot(x + w - 4, y - 3)


def robot(cx, cy):
    add(f'<g transform="translate({cx} {cy})" stroke="{INK}" stroke-width="2">'
        '<path d="M0-13V-19" /><circle cy="-21" r="2.5" fill="#e5ae45"/>'
        '<rect x="-15" y="-13" width="30" height="24" rx="6" fill="#f0cf85"/>'
        f'<circle cx="-6" cy="-2" r="2.4" fill="{INK}"/><circle cx="6" cy="-2" r="2.4" fill="{INK}"/>'
        '<path d="M-5 5H5"/></g>')


# Inputs
text(82, 72, ["PostgreSQL", "source tree"], 20, bold=True)
for i, (name, fill) in enumerate([(["GUC tables"], BLUE), (["errcodes.txt"], GREEN),
                                  (["Headers, C files"], YELLOW), (["Release notes"], RED)]):
    doc(82, 122 + i * 142, fill)
    text(82, 212 + i * 142, name, 17)
add(f'<path d="M160 118C178 118 178 130 178 150V350C178 372 182 385 198 385C182 385 178 398 178 420V640'
    f'C178 662 178 672 160 672" fill="none" stroke="{INK}" stroke-width="4"/>')
arrow([(196, 385), (238, 385)], width=7)

# Build
panel(240, 215, 160, 340, "Parse")
add('<g transform="translate(320 335)">'
    + "".join(f'<rect x="-7" y="-41" width="14" height="16" rx="3" fill="{EDGE}" transform="rotate({a})"/>'
              for a in range(0, 360, 45))
    + f'<circle r="30" fill="{BLUE}" stroke="{INK}" stroke-width="2.5"/><circle r="11" fill="{PANEL}" '
    f'stroke="{INK}" stroke-width="2.5"/></g>')
text(320, 420, ["57 release tags", "one parser per", "file type", "file, tag and", "lines kept"], 16)
arrow([(400, 385), (436, 385)])
doc(468, 350, GREY)
text(468, 442, ["Snapshot", "per release"], 16)
arrow([(500, 385), (536, 385)])

panel(538, 215, 160, 340, "Compare")
for r, on in enumerate(({0, 1, 2}, {3, 4}, {2, 4})):
    for c in range(5):
        add(f'<rect x="{562 + c * 23}" y="{292 + r * 29}" width="19" height="22" rx="3" '
            f'fill="{OK if c in on else "#fff"}" stroke="{INK}" stroke-width="1.5"/>')
text(618, 420, ["each fact becomes", "runs of releases", "where it was", "observed"], 16)
arrow([(698, 385), (736, 385)])

panel(738, 215, 170, 340, "RDF graph")
nodes = [(823, 330, BLUE), (775, 297, GREEN), (872, 293, YELLOW), (778, 367, RED), (870, 369, GREEN)]
for x, y, _ in nodes[1:]:
    add(f'<path d="M823 330L{x} {y}" stroke="{INK}" stroke-width="2.5"/>')
for i, (x, y, fill) in enumerate(nodes):
    add(f'<circle cx="{x}" cy="{y}" r="{17 if i == 0 else 12}" fill="{fill}" stroke="{INK}" stroke-width="2.5"/>')
text(823, 420, ["457 parameters", "264 SQLSTATEs", "120,137 triples", "SHACL-validated", "read-only SPARQL"], 16)

# Use
arrow([(908, 350), (934, 350), (934, 235), (968, 235)])
arrow([(908, 420), (934, 420), (934, 630), (968, 630)])

panel(970, 30, 420, 440, "Agent")
step(994, 92, 170, "Bind names", "and check version")
step(1196, 92, 170, "Draft SPARQL", "one query", model=True)
step(1196, 230, 170, "Guard and run", "SELECT, 50 rows")
step(1196, 368, 170, "Answer", "from returned rows", model=True)
step(994, 368, 170, "Check citations", "source permalinks")
arrow([(1164, 131), (1195, 131)])
arrow([(1310, 170), (1310, 229)])
arrow([(1281, 308), (1281, 367)])
arrow([(1196, 407), (1165, 407)])
arrow([(1236, 230), (1236, 171)], AMBER, 7)
text(1218, 206, "repair, up to 3", 16, bold=True, color="#8a5d0c", anchor="end")
robot(1010, 290)
text(1034, 294, "language model", 15, anchor="start")

panel(970, 520, 420, 220, "Diagnostics")
step(994, 596, 170, "Read settings", "one server")
step(1196, 596, 170, "Compare", "current and target")
arrow([(1164, 635), (1195, 635)])
text(1180, 712, "no language model", 15)

# User inputs and outputs
doc(1470, 70, BLUE)
text(1470, 162, ["Question", "and version"], 16)
arrow([(1440, 104), (1424, 104), (1424, 14), (1079, 14), (1079, 91)])
doc(1470, 232, "#cfe3cb", OK, "M-13-6L-4 4L14-16")
text(1470, 324, ["Cited answer", "and its query"], 16, bold=True, color="#3c6e39")
doc(1470, 372, "#f1d3d3", "#a94f4f", "M-10-15L10 5M10-15L-10 5")
text(1470, 464, ["Abstention", "with a reason"], 16, bold=True, color="#8f3d3d")
doc(1470, 601, "#cfe3cb", OK, "M-13-6L-4 4L14-16")
text(1470, 693, ["Upgrade", "report"], 16, bold=True, color="#3c6e39")
arrow([(1390, 266), (1441, 266)], OK, 6)
arrow([(1390, 406), (1441, 406)], "#a94f4f", 6)
arrow([(1390, 635), (1441, 635)], OK, 6)
doc(1079, 775, YELLOW)
text(1118, 805, ["pg_settings, from a session", "or a CSV export"], 16, anchor="start")
arrow([(1079, 774), (1079, 675)])

svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1540 860" role="img" '
       'font-family="Helvetica, Arial, sans-serif"><title>PG-Doctor system design</title>'
       '<rect width="1540" height="860" rx="16" fill="#fff"/>' + "\n".join(out) + "</svg>\n")
Path(__file__).with_name("design.svg").write_text(svg)
