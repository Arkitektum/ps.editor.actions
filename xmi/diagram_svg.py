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

FONT_SIZE = 9.8  # Calibri 10 pt (EA's default) in diagram units — measured on EA's PNGs
LINE = 13.05
PAD = 4.0
HEADER_PAD = 5.3  # above and below the stereotype/name block
INDENT = 22.0  # attribute and literal text (after the visibility marker)
MARGIN = 35.0  # EA crops the image to the content plus this margin
FRAME_TOP = 9.0  # extra room under the frame's name tab

INK = "#595959"  # EA theme: names and labels
FEATURE_INK = "#66413f"  # EA theme: attributes, literals, constraints, tags
SHADOW = "#d1d1d1"
EDGE_STROKE = "#69738c"  # EA theme: connectors and their heads
SHADE = 0.94  # the fill fades to this much of itself at the right edge
STROKE = "#9a8484"
FILL = "#faf3f0"  # EA's default theme fill; elements with their own BCol override it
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
        self.defs: dict[str, str] = {}

    def text(
        self,
        x: float,
        y: float,
        value: str,
        *,
        anchor: str = "start",
        bold: bool = False,
        italic: bool = False,
        fill: str = "",
    ) -> None:
        if not value:
            return
        self.styles.add(_style_key(bold, italic))
        attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"']
        if fill and fill != INK:
            attrs.append(f'fill="{fill}"')
        if anchor != "start":
            attrs.append(f'text-anchor="{anchor}"')
        if bold:
            attrs.append('font-weight="bold"')
        if italic:
            attrs.append('font-style="italic"')
        self.parts.append(f"<text {' '.join(attrs)}>{escape(value, quote=False)}</text>")

    def gradient(self, color: str) -> str:
        """EA's element fill: ``color`` on the left, slightly darker on the right."""
        gid = "g" + color.lstrip("#")
        if gid not in self.defs:
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            dark = "#" + "".join(f"{int(c * SHADE):02x}" for c in (r, g, b))
            self.defs[gid] = (
                f'<linearGradient id="{gid}"><stop offset="0.25" stop-color="{color}"/>'
                f'<stop offset="1" stop-color="{dark}"/></linearGradient>'
            )
        return f"url(#{gid})"

    def box(self, box: "_Box", fill: str, stroke: str, width: str, *, shadow: bool = True) -> None:
        w, h = box.right - box.left, box.bottom - box.top
        if shadow:
            self.parts.append(
                f'<rect x="{box.left + 1.5:.1f}" y="{box.top + 1.5:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{SHADOW}"/>'
            )
        paint = self.gradient(fill) if fill.startswith("#") else fill
        extra = f' stroke-width="{width}"' if width else ""
        self.parts.append(
            f'<rect x="{box.left:.1f}" y="{box.top:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'fill="{paint}" stroke="{stroke}"{extra}/>'
        )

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
        # EA wraps a constraint that is wider than the box (attributes are cut off instead).
        width = node.right - node.left - 2 * PAD - 1
        compartments.append((
            "constraints",
            [("", line) for c in node.constraints for line in _wrap(f"{{{c}}}", width)],
        ))
    if node.tags:
        compartments.append(("tags", [("", f"{k} = {v}") for k, v in node.tags]))

    height = HEADER_PAD + (LINE if node.parents else 0) + LINE * len(header) + HEADER_PAD
    for comp_label, comp_lines in compartments:
        height += 2 + (LINE if comp_label else 0) + LINE * len(comp_lines) + PAD
    return header, compartments, height


def _line_width(node: DiagramNode) -> str:
    try:
        width = int(node.style.get("LWth", "-1"))
    except ValueError:
        return ""
    return "" if width <= 1 else f"{width * 0.8:.1f}"


def _draw_class(canvas: _Canvas, node: DiagramNode, box: _Box, sort_features: bool) -> None:
    header, compartments, _ = _class_layout(node, sort_features)
    fill = _ea_color(node.style.get("BCol"), FILL)
    stroke = _ea_color(node.style.get("LCol"), STROKE)
    ink = _ea_color(node.style.get("BFol"), INK)
    feature_ink = _ea_color(node.style.get("BFol"), FEATURE_INK)
    canvas.box(box, fill, stroke, _line_width(node))
    canvas.clip_start(box)
    baseline = LINE * 0.72
    y = box.top + HEADER_PAD
    if node.parents:
        canvas.text(box.right - PAD, y + baseline, ", ".join(node.parents), anchor="end", italic=True, fill=ink)
        y += LINE
    for value, bold, italic in header:
        canvas.text(box.cx, y + baseline, value, anchor="middle", bold=bold, italic=italic, fill=ink)
        y += LINE
    y += HEADER_PAD
    for label, lines in compartments:
        canvas.raw(f'<line x1="{box.left:.1f}" y1="{y:.1f}" x2="{box.right:.1f}" y2="{y:.1f}" stroke="{stroke}"/>')
        y += 2
        if label:
            canvas.text(box.cx, y + baseline, label, anchor="middle", italic=True, fill=feature_ink)
            y += LINE
        for marker, value in lines:
            if marker:
                canvas.text(box.left + PAD + 1, y + baseline, marker, fill=feature_ink)
            # Literals line up with attribute names; constraints and tags start at the edge.
            x = box.left + (INDENT if marker or label == "literals" else PAD + 1)
            canvas.text(x, y + baseline, value, fill=feature_ink)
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
    for line in _wrap(node.text, box.right - box.left - 2 * PAD):
        canvas.text(box.left + PAD, y + LINE * 0.72, line)
        y += LINE
    canvas.clip_end()


def _draw_package(canvas: _Canvas, node: DiagramNode, box: _Box) -> None:
    """EA puts «stereotype» and the bold name in the tab, left aligned."""
    lines = ([(f"«{node.stereotype}»", False)] if node.stereotype else []) + [(node.name, True)]
    widest = max(text_width(text, bold=bold) for text, bold in lines)
    tab_w = min(widest + 2 * PAD + 4, box.right - box.left)
    tab_h = min(LINE * len(lines) + 2 * PAD, (box.bottom - box.top) / 2)
    fill = _ea_color(node.style.get("BCol"), FILL)
    stroke = _ea_color(node.style.get("LCol"), STROKE)
    canvas.box(_Box(box.left, box.top, box.left + tab_w, box.top + tab_h), fill, stroke, _line_width(node))
    canvas.box(_Box(box.left, box.top + tab_h, box.right, box.bottom), fill, stroke, _line_width(node))
    y = box.top + PAD
    for text, bold in lines:
        canvas.text(box.left + PAD + 1, y + LINE * 0.72, text, bold=bold)
        y += LINE


def _draw_stub(canvas: _Canvas, node: DiagramNode, box: _Box) -> None:
    canvas.box(box, FILL, STROKE, "")
    canvas.text(box.cx, box.top + HEADER_PAD + LINE * 0.72, node.name, anchor="middle", bold=True)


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
    # A direct connector (Mode=1) is a straight line; EA keeps, but ignores, the bend
    # points it had while it was routed by hand.
    middle = [] if edge.mode == 1 else list(edge.waypoints)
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
            f'L{bx - nx * half:.1f},{by - ny * half:.1f} Z" fill="#ffffff" stroke="{EDGE_STROKE}"/>',
            (bx, by),
        )
    if kind == "open":
        length, half = 9.0, 4.5
        bx, by = tip[0] - ux * length, tip[1] - uy * length
        return (
            f'<path d="M{bx + nx * half:.1f},{by + ny * half:.1f} L{tip[0]:.1f},{tip[1]:.1f} '
            f'L{bx - nx * half:.1f},{by - ny * half:.1f}" fill="none" stroke="{EDGE_STROKE}"/>',
            tip,
        )
    if kind in ("aggregate", "composite"):
        length, half = 16.0, 4.5
        mx, my = tip[0] - ux * length / 2, tip[1] - uy * length / 2
        fx, fy = tip[0] - ux * length, tip[1] - uy * length
        fill = EDGE_STROKE if kind == "composite" else "#ffffff"
        return (
            f'<path d="M{tip[0]:.1f},{tip[1]:.1f} L{mx + nx * half:.1f},{my + ny * half:.1f} '
            f'L{fx:.1f},{fy:.1f} L{mx - nx * half:.1f},{my - ny * half:.1f} Z" fill="{fill}" stroke="{EDGE_STROKE}"/>',
            (fx, fy),
        )
    return "", tip


LABEL_H = 14.0  # height EA gives a connector label (CY)
LABEL_BASELINE = 10.5  # baseline inside that label box


def _side(tip: tuple[float, float], frm: tuple[float, float], box: _Box) -> str:
    """Which side of ``box`` the connector meets at ``tip``: top, bottom, left or right."""
    distances = {
        "top": abs(tip[1] - box.top),
        "bottom": abs(tip[1] - box.bottom),
        "left": abs(tip[0] - box.left),
        "right": abs(tip[0] - box.right),
    }
    side = min(distances, key=distances.__getitem__)
    if distances[side] > 1.0:  # not on the border (should not happen): go by direction
        dx, dy = frm[0] - tip[0], frm[1] - tip[1]
        side = ("bottom" if dy > 0 else "top") if abs(dy) >= abs(dx) else ("right" if dx > 0 else "left")
    return side


def _end_labels(
    canvas: _Canvas,
    tip: tuple[float, float],
    frm: tuple[float, float],
    box: _Box,
    role: tuple[str, tuple[float, float]],
    multiplicity: tuple[str, tuple[float, float]],
    diamond: bool,
) -> None:
    """Role and multiplicity where EA puts them by default, moved by the modeller's offset.

    Measured on EA's PNGs: through the top/bottom the role goes left of the line and the
    multiplicity right of it; through a side the role goes above and the multiplicity
    below. A diamond at the end pushes the labels further out.
    """
    side = _side(tip, frm, box)
    x, y = tip
    for (text, (ox, oy)), is_role in ((role, True), (multiplicity, False)):
        if not text:
            continue
        width = text_width(text)
        if side in ("top", "bottom"):
            left = x - (6 if diamond else 4) - width if is_role else x + (11 if diamond else 4)
            gap = 8 if diamond else 1
            top = y + gap if side == "bottom" else y - gap - LABEL_H
        else:
            gap = 3
            left = x - gap - width if side == "left" else x + gap
            top = y - 4 - LABEL_H if is_role else y + 3
        canvas.text(left + ox, top + oy + LABEL_BASELINE, text)


def _draw_edge(
    canvas: _Canvas, edge: DiagramEdge, points: list[tuple[float, float]], src: _Box, dst: _Box
) -> None:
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
                if assoc_end.navigable:  # EA draws the arrow just past the diamond
                    heads.append(_head(stop, frm, "open")[0])
                if is_source:
                    start = stop
                else:
                    end = stop
            elif assoc_end.navigable:
                heads.append(_head(tip, frm, "open")[0])
    line = [start, *points[1:-1], end]
    dash = ' stroke-dasharray="5,3"' if dashed else ""
    coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in line)
    canvas.raw(f'<polyline points="{coords}" fill="none" stroke="{EDGE_STROKE}"{dash}/>')
    for svg in heads:
        canvas.raw(svg)
    if edge.kind == "association":
        def label(name: str, text: str) -> tuple[str, tuple[float, float]]:
            hidden = name in edge.hidden_labels
            return ("" if hidden else text), edge.label_offsets.get(name, (0.0, 0.0))

        diamonds = ("aggregate", "composite")
        _end_labels(
            canvas, points[0], points[1], src,
            label("LLT", edge.source_end.role), label("LLB", edge.source_end.multiplicity),
            edge.source_end.aggregation in diamonds,
        )
        _end_labels(
            canvas, points[-1], points[-2], dst,
            label("LRT", edge.target_end.role), label("LRB", edge.target_end.multiplicity),
            edge.target_end.aggregation in diamonds,
        )
        if edge.name and "LMT" not in edge.hidden_labels:
            i = len(points) // 2
            a, b = points[i - 1], points[i]
            ox, oy = edge.label_offsets.get("LMT", (0.0, 0.0))
            canvas.text((a[0] + b[0]) / 2 + ox, (a[1] + b[1]) / 2 - 4 + oy, edge.name, anchor="middle")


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
    points: list[tuple[float, float]] = []
    for edge in diagram.edges:
        src, dst = boxes.get(edge.source), boxes.get(edge.target)
        if src is None or dst is None:
            continue
        route = _route(edge, src, dst, centers[edge.source], centers[edge.target])
        points.extend(route)
        _draw_edge(canvas, edge, route, src, dst)

    # EA crops the image to what is drawn, plus a margin (and room for the frame tab).
    all_boxes = list(boxes.values()) or [_Box(0, 0, 100, 100)]
    left = min([b.left for b in all_boxes] + [x for x, _ in points])
    top = min([b.top for b in all_boxes] + [y for _, y in points])
    right = max([b.right for b in all_boxes] + [x for x, _ in points])
    bottom = max([b.bottom for b in all_boxes] + [y for _, y in points])
    dx = MARGIN - left
    dy = MARGIN + (FRAME_TOP if frame else 0) - top
    width = right + dx + MARGIN
    height = bottom + dy + MARGIN

    head: list[str] = []
    if frame:
        title = f"{_FRAME_LABEL.get(diagram.kind, diagram.kind)} {diagram.name}".strip()
        canvas.styles.add("Bold")
        tab = text_width(title, bold=True) + 16
        head.append(
            f'<rect x="6" y="6" width="{width - 12:.1f}" height="{height - 12:.1f}" fill="#ffffff" stroke="{FRAME}"/>'
            f'<path d="M6,6 H{tab:.1f} V14 L{tab - 8:.1f},22 H6" fill="#ffffff" stroke="{FRAME}"/>'
            f'<text x="10" y="17.5" font-weight="bold">{escape(title, quote=False)}</text>'
        )
    head.append(f'<g transform="translate({dx:.1f},{dy:.1f})">')
    canvas.parts.append("</g>")
    if canvas.defs:
        head.insert(0, "<defs>" + "".join(canvas.defs.values()) + "</defs>")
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
