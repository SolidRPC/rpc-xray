#!/usr/bin/env python3
import argparse
import subprocess
import tempfile
import pathlib
import random

W, H = 1200, 630
CANVAS, SURFACE, LINE = "#08090b", "#0e1014", "#282c35"
TEXT, MUTED = "#f5f3ee", "#a2a8b3"
RED, ACCENT = "#ed6a67", "#b9a0ff"
FONT = "'IBM Plex Sans', 'Helvetica Neue', Arial, sans-serif"
MONO = "ui-monospace, 'SFMono-Regular', Menlo, monospace"

random.seed(7)
px, py, pw, ph = 64, 214, 1072, 352
cx0, cx1, cy0, cy1 = px + 28, px + pw - 28, py + ph - 44, py + 96
steps = 120
value = 0.0
points = []
for index in range(steps + 1):
    t = index / steps
    burst = 6.0 if 0.33 < t < 0.40 or 0.71 < t < 0.80 else 0.0
    value += 0.35 + 1.6 * t + burst + random.random() * 0.5
    points.append(value)
top = points[-1]
coords = [(cx0 + (cx1 - cx0) * i / steps, cy0 - (cy0 - cy1) * v / top) for i, v in enumerate(points)]
line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(coords))
area = f"{line} L{cx1:.1f},{cy0:.1f} L{cx0:.1f},{cy0:.1f} Z"
grid = "".join(
    f'<line x1="{cx0}" x2="{cx1}" y1="{cy0 - (cy0 - cy1) * k / 4:.1f}" y2="{cy0 - (cy0 - cy1) * k / 4:.1f}" stroke="{LINE}" stroke-width="1"/>'
    for k in range(1, 5)
)
ex, ey = coords[-1]

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="100%" height="100%" role="img" aria-label="rpc-xray: See which RPC calls fail, how often and why.">
  <defs>
    <linearGradient id="fill" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{RED}" stop-opacity="0.32"/>
      <stop offset="1" stop-color="{RED}" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect width="100%" height="100%" fill="{CANVAS}"/>
  <text x="64" y="72" font-family="{MONO}" font-size="22" fill="{ACCENT}">rpc-xray</text>
  <text x="64" y="147" font-family="{FONT}" font-size="46" font-weight="600" fill="{TEXT}">See which RPC calls fail, how often and why.</text>
  <rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="6" fill="{SURFACE}" stroke="{LINE}"/>
  <text x="{px + 28}" y="{py + 40}" font-family="{FONT}" font-size="18" fill="{MUTED}">Failed RPC calls in the selected range</text>
  <text x="{px + 28}" y="{py + 84}" font-family="{FONT}" font-size="44" font-weight="600" fill="{RED}">48,211</text>
  {grid}
  <path d="{area}" fill="url(#fill)"/>
  <path d="{line}" fill="none" stroke="{RED}" stroke-width="3.5" stroke-linejoin="round" stroke-linecap="round"/>
  <circle cx="{ex:.1f}" cy="{ey:.1f}" r="6" fill="{RED}"/>
</svg>
'''

parser = argparse.ArgumentParser()
parser.add_argument("--chrome", help="Chrome or Chromium executable for rendering hero.png")
args = parser.parse_args()
path = pathlib.Path(__file__).resolve().with_name("hero.svg")
path.write_text(svg)
if args.chrome:
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([
            args.chrome, "--headless", "--no-first-run", "--disable-background-networking",
            f"--user-data-dir={profile}", f"--window-size={W},{H}", "--hide-scrollbars",
            "--force-device-scale-factor=1", f"--screenshot={path.with_suffix('.png')}",
            path.as_uri(),
        ], check=True)
