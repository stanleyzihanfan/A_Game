#!/usr/bin/env python3
"""
Render the launch_client.py `--lan` behaviour matrix as a standalone SVG.

Kept as a script rather than a checked-in picture so the chart is regenerated
from the same facts the launcher documents, instead of drifting from them.

Usage:
    python3 engine/docs/make_lan_flag_matrix.py
    python3 engine/docs/make_lan_flag_matrix.py > engine/docs/lan_flag_matrix.svg
"""
import os

# -- Rows: one per in-game menu button, one column per launch mode ------------
#
# Each cell is the observable behaviour for that button. These mirror the code:
#   * the lobby bind comes from launch_client.resolve_bind_host()
#   * the link answer comes from control_plane.local_only()
#   * the panel wording comes from connect_menu/client_preload.js
ROWS = [
    {
        "button": "Singleplayer",
        "local": ("works", "Plays the game this page belongs to. Nothing else starts."),
        "lan": ("works", "Identical: the game is already yours; the lobby is not involved."),
    },
    {
        "button": "LAN",
        "local": ("blocked", "No link to give. Panel explains it, hides the address, and LAN falls back to playing locally (button reads Play)."),
        "lan": ("works", "Shows ws://<lan-ip>:<port>/lane/<token>/server plus a copy button, and every candidate address."),
    },
    {
        "button": "Multiplayer",
        "local": ("works", "Outbound only: you join someone else's server. Your own ports stay closed."),
        "lan": ("works", "Unchanged. Your lobby being open does not affect joining others."),
    },
]

FACTS = [
    ("Console link printed",
     "Only http://127.0.0.1:<port> + \"Local only\" hint",
     "http://127.0.0.1:<port> AND http://<lan-ip>:<port>"),
    ("Lobby socket binds",
     "127.0.0.1 — unreachable from other machines",
     "0.0.0.0 — reachable from the network"),
    ("GET /api/lane/<t>/links",
     "{\"links\": [], \"local_only\": true}",
     "{\"links\": [2 addresses], \"local_only\": false}"),
    ("Game instance sockets",
     "loopback 127.0.0.1:<8001+>",
     "loopback 127.0.0.1:<8001+> (unchanged)"),
]

COLOURS = {
    "works":   ("#1f5136", "#2f7a52", "#b7f0cf"),
    "blocked": ("#4a2320", "#7a3a34", "#f3bdb6"),
}

W = 1180
PAD = 34
COL_LABEL = 172
COL_W = (W - PAD * 2 - COL_LABEL) // 2


def esc(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&quot;"))


def wrap(text, width):
    """Greedy word wrap by character count."""
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if len(trial) <= width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def cell(x, y, w, h, kind, body, title):
    """Draw one behaviour cell."""
    fill, stroke, text_fill = COLOURS[kind]
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
           f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>']
    badge = "WORKS" if kind == "works" else "NO LINK"
    out.append(f'<text x="{x + 14}" y="{y + 22}" font-size="11" font-weight="700" '
               f'letter-spacing="0.8" fill="{text_fill}">{badge}</text>')
    ty = y + 42
    for line in wrap(body, 56):
        out.append(f'<text x="{x + 14}" y="{ty}" font-size="12.5" fill="{text_fill}">{esc(line)}</text>')
        ty += 17
    return "\n".join(out)


def build():
    parts = []
    y = PAD

    parts.append(f'<text x="{PAD}" y="{y + 16}" font-size="21" font-weight="700" '
                 f'fill="#e8ecf4">launch_client.py: what each menu button does, with and without --lan</text>')
    y += 30
    parts.append(f'<text x="{PAD}" y="{y + 14}" font-size="13" fill="#9fb4d4">'
                 f'Default launch is private: loopback only, no network link printed. '
                 f'--lan is the single opt-in for both the socket and the shared link.</text>')
    y += 34

    col_x = [PAD + COL_LABEL, PAD + COL_LABEL + COL_W + 16]
    heads = [("WITHOUT --lan  (default)", "#2b3340"), ("WITH --lan", "#1f3a4f")]
    for (label, fill), x in zip(heads, col_x):
        parts.append(f'<rect x="{x}" y="{y}" width="{COL_W - 16}" height="34" rx="7" fill="{fill}"/>')
        parts.append(f'<text x="{x + 14}" y="{y + 22}" font-size="13.5" font-weight="700" '
                     f'fill="#e8ecf4">{esc(label)}</text>')
    y += 34 + 10

    # -- Menu button rows -----------------------------------------------------
    for row in ROWS:
        parts.append(f'<text x="{PAD}" y="{y + 24}" font-size="14" font-weight="700" '
                     f'fill="#e8ecf4">{esc(row["button"])}</text>')
        parts.append(f'<text x="{PAD}" y="{y + 42}" font-size="11" fill="#7d8ea8">menu button</text>')
        h = 96
        for x, key in zip(col_x, ("local", "lan")):
            kind, body = row[key]
            parts.append(cell(x, y - 6, COL_W - 16, h, kind, body, row["button"]))
        y += h + 16

    # -- Divider + the machine facts underneath -------------------------------
    y += 12
    parts.append(f'<line x1="{PAD}" y1="{y}" x2="{W - PAD}" y2="{y}" stroke="#39404f" stroke-width="1"/>')
    y += 26
    parts.append(f'<text x="{PAD}" y="{y}" font-size="15" font-weight="700" fill="#e8ecf4">'
                 f'What actually changes under the menu</text>')
    y += 20
    for label, local, lan in FACTS:
        parts.append(f'<text x="{PAD}" y="{y + 4}" font-size="12.5" font-weight="600" '
                     f'fill="#c3d0e2">{esc(label)}</text>')
        y += 18
        for x, value, tint in zip(col_x, (local, lan), ("#f3bdb6", "#b7f0cf")):
            for line in wrap(value, 62):
                parts.append(f'<text x="{x}" y="{y}" font-size="12" fill="{tint}" '
                             f'font-family="ui-monospace, monospace">{esc(line)}</text>')
                y += 16
        y += 14

    h_total = y + PAD - 10
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h_total}" '
            f'viewBox="0 0 {W} {h_total}" font-family="-apple-system, Segoe UI, Roboto, sans-serif">\n'
            f'<rect width="{W}" height="{h_total}" fill="#0b0e13"/>')
    return head + "\n" + "\n".join(parts) + "\n</svg>\n"


if __name__ == "__main__":
    import sys
    svg = build()
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as fh:
            fh.write(svg)
    else:
        sys.stdout.write(svg)
