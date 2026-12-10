"""Compact QR codes for the live app URL in interactive terminals and HTML reports (#12)."""

from __future__ import annotations

import segno


def render_terminal_qr(url: str, *, unicode: bool = True, border: int = 1, trim: bool = True) -> str:
    """Render ``url`` as a compact terminal QR block (UTF-8 half-blocks or plain ASCII).

    ``border`` is the quiet zone in modules. ``trim=False`` keeps trailing spaces, so a block printed on a coloured
    (white) background keeps its right-hand quiet zone.
    """
    if not str(url).strip():
        return ""
    qr = segno.make(str(url), error="l", boost_error=False)
    rows = [list(row) for row in qr.matrix_iter(border=max(0, int(border)))]
    finish = str.rstrip if trim else (lambda line: line)
    if not unicode:
        return "\n".join(finish("".join("##" if cell else "  " for cell in row)) for row in rows)
    lines: list[str] = []
    width = len(rows[0]) if rows else 0
    for idx in range(0, len(rows), 2):
        top = rows[idx]
        bottom = rows[idx + 1] if idx + 1 < len(rows) else [0] * width
        chars: list[str] = []
        for t, b in zip(top, bottom):
            if t and b:
                chars.append("█")
            elif t:
                chars.append("▀")
            elif b:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append(finish("".join(chars)))
    return "\n".join(lines)


def render_svg_qr(url: str, *, size: int = 92) -> str:
    """Render a self-contained inline SVG QR code for validated ``http://`` / ``https://`` URLs only."""
    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return ""
    qr = segno.make(text, error="l", boost_error=False)
    rows = [list(row) for row in qr.matrix_iter(border=1)]
    modules = len(rows)
    if modules == 0:
        return ""
    path_parts = [
        f"M{x},{y}h1v1h-1z"
        for y, row in enumerate(rows)
        for x, cell in enumerate(row)
        if cell
    ]
    px = max(48, int(size))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {modules} {modules}" '
        f'width="{px}" height="{px}" role="img" aria-label="QR code for live app URL" '
        'shape-rendering="crispEdges">'
        f'<rect width="{modules}" height="{modules}" fill="#ffffff"/>'
        f'<path fill="#111111" d="{"".join(path_parts)}"/>'
        "</svg>"
    )
