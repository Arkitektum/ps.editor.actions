"""Render an :class:`~xmi.diagrams.EaDiagram` to a self-contained SVG with EA's layout.

The SVG embeds a subset of Carlito (metric-compatible with Calibri, EA's font) as
``PsDiagramSans`` — see ``xmi/fonts/README.md``. Embedding is what keeps the diagram
identical everywhere: an SVG shown through ``<img>`` may not load fonts from outside the
file, and Calibri itself is only installed on Windows.

Units are EA diagram units. ``scale`` only sets the default display size; the default
1.36 matches the size of the PNGs EA exports (and objektkatalog.geonorge.no shows).
"""
from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path

from .diagrams import DiagramEdge, DiagramNode, EaDiagram, NodeAttribute

__all__ = ["render_diagram_svg"]

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FAMILY = "PsDiagramSans"

FONT_SIZE = 8.8  # Calibri 9 pt at EA's 100 % zoom, in diagram units
LINE = 13.1
PAD = 4.0
INDENT = 16.0  # attribute text after the visibility marker
MARGIN = 10.0

INK = "#000000"
STROKE = "#8c7b7b"
FILL = "#fcfbfb"
NOTE_STROKE = "#7f9db9"
FRAME = "#404040"

_VISIBILITY = {"public": "+", "private": "-", "protected": "#", "package": "~"}
_FRAME_LABEL = {"class": "class", "package": "pkg", "logical": "class"}


# ── font metrics ───────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def _metrics() -> dict:
    return json.loads((FONT_DIR / "metrics.json").read_text(encoding="utf-8"))


def _style_key(bold: bool, italic: bool) -> str:
    return {(False, False): "Regular", (True, False): "Bold", (False, True): "Italic", (True, True): "BoldItalic"}[(bold, italic)]


def text_width(text: str, *, bold: bool = False, italic: bool = False, size: float = FONT_SIZE) -> float:
    style = _metrics()["styles"][_style_key(bold, italic)]
    advances = style["advances"]
    fallback = advances.get("n", style["unitsPerEm"] // 2)
    units = sum(advances.get(ch, fallback) for ch in text)
    return units * size / style["unitsPerEm"]


def _wrap(text: str, width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if current and text_width(candidate) > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        lines.append(current)
    return lines


@lru_cache(maxsize=4)
def _font_face(style: str) -> str:
    info = _metrics()["styles"][style]
    data = base64.b64encode((FONT_DIR / info["file"]).read_bytes()).decode("ascii")
    return (
        f"@font-face{{font-family:{FAMILY};font-weight:{info['weight']};"
        f"font-style:{info['style']};src:url(data:font/woff2;base64,{data}) format('woff2')}}"
    )


# ── drawing helpers ────────────────────────────────────────────────────────


@dataclass
class _Box:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def cx(self) -> float:
        return (self.left + self.right) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2

    def contains(self, x: float, y: float) -> bool:
        return self.left < x < self.right and self.top < y < self.bottom


class _Canvas:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.styles: set[str] = set()
        self._clip = 0

    def text(
        self,
        x: float,
        y: float,
        value: str,
        *,
        anchor: str = "start",
        bold: bool = False,
        italic: bool = False,
    ) -> None:
        if not value:
            return
        self.styles.add(_style_key(bold, italic))
        attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"']
        if anchor != "start":
            attrs.append(f'text-anchor="{anchor}"')
        if bold:
            attrs.append('font-weight="bold"')
        if italic:
            attrs.append('font-style="italic"')
        self.parts.append(f"<text {' '.join(attrs)}>{escape(value, quote=False)}</text>")

    def raw(self, svg: str) -> None:
        self.parts.append(svg)

    def clip_start(self, box: _Box) -> None:
        self._clip += 1
        cid = f"c{self._clip}"
        self.parts.append(
            f'<clipPath id="{cid}"><rect x="{box.left:.1f}" y="{box.top:.1f}" '
            f'width="{box.right - box.left:.1f}" height="{box.bottom - box.top:.1f}"/></clipPath>'
            f'<g clip-path="url(#{cid})">'
        )

    def clip_end(self) -> None:
        self.parts.append("</g>")


def _ea_color(value: str | None, default: str) -> str:
    """EA colours are BGR integers; -1 means "theme default"."""
    try:
        number = int(value or "-1")
    except ValueError:
        return default
    if number < 0:
        return default
    r, g, b = number & 0xFF, (number >> 8) & 0xFF, (number >> 16) & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def _multiplicity(attr: NodeAttribute) -> str:
    lower = attr.lower or "1"
    upper = "*" if attr.upper in ("-1", "*", "n") else (attr.upper or "1")
    if (lower, upper) == ("1", "1"):
        return ""
    return f" [{lower}..{upper}]"


def _attribute_lines(node: DiagramNode, sort_features: bool) -> tuple[str, list[tuple[str, str]]]:
    """(compartment label, [(visibility marker, text)])."""
    attrs = list(node.attributes)
    if node.is_enumeration:
        return "literals", [("", a.name + (f" = {a.initial}" if a.initial else "")) for a in attrs]
    if sort_features:
        attrs.sort(key=lambda a: a.name.lower())
    lines = []
    for attr in attrs:
        marker = _VISIBILITY.get(attr.visibility, "+")
        if node.is_codelist or not attr.type_name:
            body = attr.name + (f" = {attr.initial}" if attr.initial else "")
        else:
            body = f"{attr.name}: {attr.type_name}{_multiplicity(attr)}"
        lines.append((marker, body))
    return "", lines


def _class_layout(node: DiagramNode, sort_features: bool):
    """Header lines and compartments, plus the height EA would need to show them."""
    header: list[tuple[str, bool, bool]] = []  # (text, bold, italic)
    if node.stereotype:
        header.append((f"«{node.stereotype}»", False, False))
    full = f"{node.qualifier}{node.name}"
    room = node.right - node.left - 2 * PAD
    if node.qualifier and text_width(full, bold=True, italic=node.abstract) > room:
        # EA wraps a qualified name that does not fit; break after the package name.
        header.append((node.qualifier, True, node.abstract))
        header.append((node.name, True, node.abstract))
    else:
        header.append((full, True, node.abstract))
    compartments: list[tuple[str, list[tuple[str, str]]]] = []
    label, lines = _attribute_lines(node, sort_features)
    if lines:
        compartments.append((label, lines))
    if node.constraints:
        compartments.append(("constraints", [("", f"{{{c}}}") for c in node.constraints]))
    if node.tags:
        compartments.append(("tags", [("", f"{k} = {v}") for k, v in node.tags]))

    height = PAD + (LINE if node.parents else 0) + LINE * len(header) + PAD
    for comp_label, comp_lines in compartments:
        height += 2 + (LINE if comp_label else 0) + LINE * len(comp_lines) + PAD
    return header, compartments, height


def _draw_class(canvas: _Canvas, node: DiagramNode, box: _Box, sort_features: bool) -> None:
    header, compartments, _ = _class_layout(node, sort_features)
    fill = _ea_color(node.style.get("BCol"), FILL)
    canvas.clip_start(box)
    canvas.raw(
        f'<rect x="{box.left:.1f}" y="{box.top:.1f}" width="{box.right - box.left:.1f}" '
        f'height="{box.bottom - box.top:.1f}" fill="{fill}" stroke="{STROKE}"/>'
    )
    baseline = LINE * 0.72
    y = box.top + PAD
    if node.parents:
        canvas.text(box.right - PAD, y + baseline, ", ".join(node.parents), anchor="end", italic=True)
        y += LINE
    for value, bold, italic in header:
        canvas.text(box.cx, y + baseline, value, anchor="middle", bold=bold, italic=italic)
        y += LINE
    y += PAD
    for label, lines in compartments:
        canvas.raw(f'<line x1="{box.left:.1f}" y1="{y:.1f}" x2="{box.right:.1f}" y2="{y:.1f}" stroke="{STROKE}"/>')
        y += 2
        if label:
            canvas.text(box.cx, y + baseline, label, anchor="middle", italic=True)
            y += LINE
        for marker, value in lines:
            if marker:
                canvas.text(box.left + PAD + 1, y + baseline, marker)
                canvas.text(box.left + INDENT, y + baseline, value)
            else:
                canvas.text(box.left + PAD + 1, y + baseline, value)
            y += LINE
        y += PAD
    canvas.clip_end()


def _draw_note(canvas: _Canvas, node: DiagramNode, box: _Box, *, border: bool) -> None:
    fold = 8.0
    if border:
        l, t, r, b = box.left, box.top, box.right, box.bottom
        canvas.raw(
            f'<path d="M{l:.1f},{t:.1f} H{r - fold:.1f} L{r:.1f},{t + fold:.1f} V{b:.1f} H{l:.1f} Z" '
            f'fill="{_ea_color(node.style.get("BCol"), "#ffffff")}" stroke="{NOTE_STROKE}"/>'
            f'<path d="M{r - fold:.1f},{t:.1f} V{t + fold:.1f} H{r:.1f}" fill="none" stroke="{NOTE_STROKE}"/>'
        )
    canvas.clip_start(box)
    y = box.top + PAD + 2
    for line in _wrap(node.text, box.right - box.left - 2 * PAD - (fold if border else 0)):
        canvas.text(box.left + PAD, y + LINE * 0.72, line)
        y += LINE
    canvas.clip_end()


def _draw_package(canvas: _Canvas, node: DiagramNode, box: _Box) -> None:
    tab_w = min(max(text_width(node.name, bold=True) * 0.5, 30.0), (box.right - box.left) * 0.45)
    tab_h = 10.0
    fill = _ea_color(node.style.get("BCol"), FILL)
    canvas.raw(
        f'<rect x="{box.left:.1f}" y="{box.top:.1f}" width="{tab_w:.1f}" height="{tab_h:.1f}" fill="{fill}" stroke="{STROKE}"/>'
        f'<rect x="{box.left:.1f}" y="{box.top + tab_h:.1f}" width="{box.right - box.left:.1f}" '
        f'height="{box.bottom - box.top - tab_h:.1f}" fill="{fill}" stroke="{STROKE}"/>'
    )
    canvas.text(box.cx, (box.top + tab_h + box.bottom) / 2 + LINE * 0.3, node.name, anchor="middle", bold=True)


def _draw_stub(canvas: _Canvas, node: DiagramNode, box: _Box) -> None:
    canvas.raw(
        f'<rect x="{box.left:.1f}" y="{box.top:.1f}" width="{box.right - box.left:.1f}" '
        f'height="{box.bottom - box.top:.1f}" fill="{FILL}" stroke="{STROKE}"/>'
    )
    canvas.text(box.cx, box.top + PAD + LINE * 0.72, node.name, anchor="middle", bold=True)


def _draw_boundary(canvas: _Canvas, node: DiagramNode, box: _Box) -> None:
    fill = _ea_color(node.style.get("BCol"), "none")
    canvas.raw(
        f'<rect x="{box.left:.1f}" y="{box.top:.1f}" width="{box.right - box.left:.1f}" '
        f'height="{box.bottom - box.top:.1f}" fill="{fill}" stroke="{STROKE}"/>'
    )
    canvas.text(box.left + PAD, box.top + PAD + LINE * 0.72, node.name, bold=True)


# ── connectors ─────────────────────────────────────────────────────────────


def _inside(point: tuple[float, float], box: _Box) -> tuple[float, float]:
    """``point`` moved just inside ``box`` (EA anchors may sit on, or past, the edge)."""
    eps = 0.5
    return (
        min(max(point[0], box.left + eps), box.right - eps),
        min(max(point[1], box.top + eps), box.bottom - eps),
    )


def _exit_point(start: tuple[float, float], toward: tuple[float, float], box: _Box) -> tuple[float, float]:
    """Where the segment from ``start`` (inside the box) toward ``toward`` leaves ``box``."""
    x0, y0 = _inside(start, box)
    dx, dy = toward[0] - x0, toward[1] - y0
    candidates = []
    if dx:
        candidates += [(box.left - x0) / dx, (box.right - x0) / dx]
    if dy:
        candidates += [(box.top - y0) / dy, (box.bottom - y0) / dy]
    hits = [
        t for t in candidates
        if t > 0
        and box.left - 0.01 <= x0 + t * dx <= box.right + 0.01
        and box.top - 0.01 <= y0 + t * dy <= box.bottom + 0.01
    ]
    t = min(hits) if hits else 0.0
    return (x0 + t * dx, y0 + t * dy)


def _tree_route(edge: DiagramEdge, src: _Box, dst: _Box, start, end) -> list[tuple[float, float]] | None:
    """Orthogonal routes for EA's tree styles and auto-routed connectors.

    V / H: out of the source and into the target on facing sides, bending halfway.
    LV ("lateral vertical"): sideways out of the source, then vertically into the target.
    LH ("lateral horizontal"): vertically out of the source, then sideways into the target.
    """
    tree = edge.tree.upper()
    if not tree and edge.mode == 2:
        tree = "V" if edge.edge in (1, 3) else "H"
    sx, sy = _inside(start, src)
    tx, ty = _inside(end, dst)
    if tree == "V":
        y0 = src.top if dst.cy < src.cy else src.bottom
        y1 = dst.bottom if dst.cy < src.cy else dst.top
        mid = (y0 + y1) / 2
        return [(sx, y0), (sx, mid), (tx, mid), (tx, y1)]
    if tree == "H":
        x0 = src.left if dst.cx < src.cx else src.right
        x1 = dst.right if dst.cx < src.cx else dst.left
        mid = (x0 + x1) / 2
        return [(x0, sy), (mid, sy), (mid, ty), (x1, ty)]
    if tree == "LV":
        x0 = src.right if tx > src.right else src.left if tx < src.left else None
        if x0 is None:  # target straight above/below: plain vertical line
            return None
        if dst.top <= sy <= dst.bottom:  # target beside: plain horizontal line
            return [(x0, sy), (dst.left if tx > src.right else dst.right, sy)]
        y1 = dst.top if sy < dst.top else dst.bottom
        return [(x0, sy), (tx, sy), (tx, y1)]
    if tree == "LH":
        y0 = src.bottom if ty > src.bottom else src.top if ty < src.top else None
        if y0 is None:
            return None
        if dst.left <= sx <= dst.right:
            return [(sx, y0), (sx, dst.top if ty > src.bottom else dst.bottom)]
        x1 = dst.left if sx < dst.left else dst.right
        return [(sx, y0), (sx, ty), (x1, ty)]
    return None


def _route(edge: DiagramEdge, src: _Box, dst: _Box, src_center, dst_center) -> list[tuple[float, float]]:
    start = (src_center[0] + edge.start_offset[0], src_center[1] + edge.start_offset[1])
    end = (dst_center[0] + edge.end_offset[0], dst_center[1] + edge.end_offset[1])
    middle = list(edge.waypoints)
    if not middle:
        tree = _tree_route(edge, src, dst, start, end)
        if tree:
            return tree
    first = _exit_point(start, middle[0] if middle else end, src)
    last = _exit_point(end, middle[-1] if middle else start, dst)
    return [first, *middle, last]


def _unit(a, b) -> tuple[float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy) or 1.0
    return dx / length, dy / length


def _head(tip, frm, kind: str) -> tuple[str, tuple[float, float]]:
    """Arrow head at ``tip``; returns (svg, point where the line should stop)."""
    ux, uy = _unit(frm, tip)
    nx, ny = -uy, ux
    if kind == "triangle":
        length, half = 11.0, 6.5
        bx, by = tip[0] - ux * length, tip[1] - uy * length
        return (
            f'<path d="M{tip[0]:.1f},{tip[1]:.1f} L{bx + nx * half:.1f},{by + ny * half:.1f} '
            f'L{bx - nx * half:.1f},{by - ny * half:.1f} Z" fill="#ffffff" stroke="{STROKE}"/>',
            (bx, by),
        )
    if kind == "open":
        length, half = 9.0, 4.5
        bx, by = tip[0] - ux * length, tip[1] - uy * length
        return (
            f'<path d="M{bx + nx * half:.1f},{by + ny * half:.1f} L{tip[0]:.1f},{tip[1]:.1f} '
            f'L{bx - nx * half:.1f},{by - ny * half:.1f}" fill="none" stroke="{STROKE}"/>',
            tip,
        )
    if kind in ("aggregate", "composite"):
        length, half = 16.0, 4.5
        mx, my = tip[0] - ux * length / 2, tip[1] - uy * length / 2
        fx, fy = tip[0] - ux * length, tip[1] - uy * length
        fill = STROKE if kind == "composite" else "#ffffff"
        return (
            f'<path d="M{tip[0]:.1f},{tip[1]:.1f} L{mx + nx * half:.1f},{my + ny * half:.1f} '
            f'L{fx:.1f},{fy:.1f} L{mx - nx * half:.1f},{my - ny * half:.1f} Z" fill="{fill}" stroke="{STROKE}"/>',
            (fx, fy),
        )
    return "", tip


def _end_labels(canvas: _Canvas, tip, frm, role: str, multiplicity: str) -> None:
    """Role on one side of the line, multiplicity on the other, just outside the box."""
    ux, uy = _unit(tip, frm)  # pointing away from the box
    base_x, base_y = tip[0] + ux * 6, tip[1] + uy * 6
    if abs(uy) >= abs(ux):  # leaves the box through top/bottom
        y = base_y + (LINE * 0.75 if uy > 0 else -2)
        canvas.text(base_x - 3, y, role, anchor="end")
        canvas.text(base_x + 3, y, multiplicity)
    else:  # leaves through left/right
        anchor = "start" if ux > 0 else "end"
        canvas.text(base_x, base_y - 3, role, anchor=anchor)
        canvas.text(base_x, base_y + LINE * 0.75, multiplicity, anchor=anchor)


def _draw_edge(canvas: _Canvas, edge: DiagramEdge, points: list[tuple[float, float]]) -> None:
    if len(points) < 2:
        return
    heads: list[str] = []
    start, end = points[0], points[-1]
    dashed = edge.kind in ("realization", "dependency", "notelink")
    if edge.kind in ("generalization", "realization"):
        svg, end = _head(points[-1], points[-2], "triangle")
        heads.append(svg)
    elif edge.kind == "dependency":
        heads.append(_head(points[-1], points[-2], "open")[0])
    elif edge.kind == "association":
        for assoc_end, tip, frm, is_source in (
            (edge.source_end, points[0], points[1], True),
            (edge.target_end, points[-1], points[-2], False),
        ):
            if assoc_end.aggregation in ("aggregate", "composite"):
                svg, stop = _head(tip, frm, assoc_end.aggregation)
                heads.append(svg)
                if is_source:
                    start = stop
                else:
                    end = stop
            elif assoc_end.navigable:
                heads.append(_head(tip, frm, "open")[0])
    line = [start, *points[1:-1], end]
    dash = ' stroke-dasharray="5,3"' if dashed else ""
    coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in line)
    canvas.raw(f'<polyline points="{coords}" fill="none" stroke="{STROKE}"{dash}/>')
    for svg in heads:
        canvas.raw(svg)
    if edge.kind == "association":
        if not {"LLT", "LLB"} <= edge.hidden_labels:
            _end_labels(
                canvas, points[0], points[1],
                "" if "LLT" in edge.hidden_labels else edge.source_end.role,
                "" if "LLB" in edge.hidden_labels else edge.source_end.multiplicity,
            )
        if not {"LRT", "LRB"} <= edge.hidden_labels:
            _end_labels(
                canvas, points[-1], points[-2],
                "" if "LRT" in edge.hidden_labels else edge.target_end.role,
                "" if "LRB" in edge.hidden_labels else edge.target_end.multiplicity,
            )
        if edge.name and "LMT" not in edge.hidden_labels:
            i = len(points) // 2
            a, b = points[i - 1], points[i]
            canvas.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 - 4, edge.name, anchor="middle")


# ── diagram ────────────────────────────────────────────────────────────────


def render_diagram_svg(
    diagram: EaDiagram,
    *,
    scale: float = 1.36,
    sort_features: bool = True,
    frame: bool = True,
) -> str:
    """Render ``diagram`` as a standalone SVG document (fonts embedded).

    ``sort_features`` sorts attributes alphabetically, like EA's «Sort Features
    Alphabetically» preference (a user setting, not stored in the XMI file).
    """
    canvas = _Canvas()
    boxes: dict[str, _Box] = {}
    centers: dict[str, tuple[float, float]] = {}
    for node in diagram.nodes:
        box = _Box(node.left, node.top, node.right, node.bottom)
        if node.kind == "class":
            # EA grows a box downwards when its compartments do not fit.
            _, _, needed = _class_layout(node, sort_features)
            box.bottom = max(box.bottom, box.top + needed)
        if node.duid:
            boxes[node.duid] = box
            centers[node.duid] = (node.cx, node.cy)

    def box_of(node: DiagramNode) -> _Box:
        return boxes.get(node.duid) or _Box(node.left, node.top, node.right, node.bottom)

    # Boundaries behind everything, then elements, then connectors on top (as EA).
    for node in diagram.nodes:
        if node.kind == "boundary":
            _draw_boundary(canvas, node, box_of(node))
    for node in diagram.nodes:
        box = box_of(node)
        if node.kind == "class":
            _draw_class(canvas, node, box, sort_features)
        elif node.kind in ("note", "text"):
            _draw_note(canvas, node, box, border=node.kind == "note")
        elif node.kind == "package":
            _draw_package(canvas, node, box)
        elif node.kind == "stub":
            _draw_stub(canvas, node, box)
    for edge in diagram.edges:
        src, dst = boxes.get(edge.source), boxes.get(edge.target)
        if src is None or dst is None:
            continue
        _draw_edge(canvas, edge, _route(edge, src, dst, centers[edge.source], centers[edge.target]))

    all_boxes = list(boxes.values()) or [_Box(0, 0, 100, 100)]
    width = max(b.right for b in all_boxes) + MARGIN
    height = max(b.bottom for b in all_boxes) + MARGIN

    head: list[str] = []
    if frame:
        title = f"{_FRAME_LABEL.get(diagram.kind, diagram.kind)} {diagram.name}".strip()
        canvas.styles.add("Bold")
        tab = text_width(title, bold=True) + 16
        head.append(
            f'<rect x="1" y="1" width="{width - 2:.1f}" height="{height - 2:.1f}" fill="#ffffff" stroke="{FRAME}"/>'
            f'<path d="M1,1 H{tab:.1f} V9 L{tab - 8:.1f},17 H1" fill="#ffffff" stroke="{FRAME}"/>'
            f'<text x="5" y="12.5" font-weight="bold">{escape(title, quote=False)}</text>'
        )
    faces = "".join(_font_face(style) for style in sorted(canvas.styles))
    label = escape(diagram.name, quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width * scale:.0f}" height="{height * scale:.0f}" '
        f'viewBox="0 0 {width:.1f} {height:.1f}" role="img" aria-label="{label}">\n'
        f"<title>{escape(diagram.name, quote=False)}</title>\n"
        f"<style>{faces}text{{text-rendering:geometricPrecision;font-family:{FAMILY},Calibri,Carlito,sans-serif;font-size:{FONT_SIZE}px;fill:{INK}}}"
        f"rect,path,line,polyline{{stroke-width:0.8}}</style>\n"
        + "\n".join(head + canvas.parts)
        + "\n</svg>\n"
    )
