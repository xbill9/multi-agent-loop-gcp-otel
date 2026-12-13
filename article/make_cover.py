"""Cover: four agents at the bottom send three signals (spans, log lines, a metric
line) up into one cloud. Textless. Drawn at 2x, saved at 1376x578 for dev.to.

    python3 article/make_cover.py article/devto-cover.jpg
"""
import math
import sys

from PIL import Image, ImageDraw, ImageFilter

W, H, S = 1376, 578, 2
BG, BLUE, ORANGE, TEAL, PINK, GREY = "#0f1426", "#5b8cff", "#ff9447", "#14b8a6", "#ee5f9f", "#3b4766"

img = Image.new("RGB", (W * S, H * S), BG)
glow = Image.new("RGB", img.size, BG)
d, g = ImageDraw.Draw(img), ImageDraw.Draw(glow)


def p(x, y):
    return x * S, y * S


# the cloud, top centre
cx, cy = 688, 120
for dx, dy, r in [(-120, 20, 58), (-50, -10, 78), (40, -20, 88), (125, 15, 62), (0, 35, 70), (-85, 40, 50), (90, 42, 52)]:
    x, y = cx + dx, cy + dy
    d.ellipse([*p(x - r, y - r), *p(x + r, y + r)], fill="#1f2a48")
d.rounded_rectangle([*p(cx - 175, cy + 20), *p(cx + 185, cy + 92)], radius=36 * S, fill="#1f2a48")

# four agents along the bottom, joined by an orange line
xs = [388, 588, 788, 988]
by = 470
g.line([*p(xs[0], by), *p(xs[-1], by)], fill=ORANGE, width=10 * S)
d.line([*p(xs[0], by), *p(xs[-1], by)], fill=ORANGE, width=3 * S)
for i, x in enumerate(xs):
    c = PINK if i == 0 else BLUE
    d.rounded_rectangle([*p(x - 34, by - 34), *p(x + 34, by + 34)], radius=14 * S, fill=c)
    for ex in (-12, 12):
        d.ellipse([*p(x + ex - 5, by - 10), *p(x + ex + 5, by)], fill=BG)
    d.rounded_rectangle([*p(x - 13, by + 9), *p(x + 13, by + 14)], radius=2 * S, fill=BG)


def curve(x0, y0, x1, y1, bend, n=60):
    return [(x0 + (x1 - x0) * t + bend * math.sin(math.pi * t), y0 + (y1 - y0) * t) for t in (i / n for i in range(n + 1))]


# ribbon 1, spans: short stacked bars climbing from the first agent
for k, (x, y) in enumerate(curve(xs[0] + 40, by - 60, cx - 110, cy + 110, -40, 8)[1:-1]):
    w = 70 - k * 4
    col = [BLUE, ORANGE, TEAL][k % 3]
    d.rounded_rectangle([*p(x - w / 2, y - 6), *p(x + w / 2, y + 6)], radius=6 * S, fill=col)

# ribbon 2, log lines: a stream of dots from the middle agents
for (x, y) in curve((xs[1] + xs[2]) / 2, by - 60, cx, cy + 115, 30, 22)[1:-1]:
    g.ellipse([*p(x - 9, y - 9), *p(x + 9, y + 9)], fill=TEAL)
    d.ellipse([*p(x - 5, y - 5), *p(x + 5, y + 5)], fill=TEAL)

# ribbon 3, a metric: a rising stepped line from the last agent
pts = curve(xs[3] - 40, by - 60, cx + 120, cy + 110, 45, 9)
step = []
for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
    step += [(x0, y0), (x1, y0), (x1, y1)]
g.line([p(*q) for q in step], fill=ORANGE, width=12 * S, joint="curve")
d.line([p(*q) for q in step], fill=ORANGE, width=5 * S, joint="curve")

glow = glow.filter(ImageFilter.GaussianBlur(14 * S))
out = Image.blend(glow, img, 0.75)
out = Image.composite(img, out, img.convert("L").point(lambda v: 255 if v > 40 else 0))
out.resize((W, H), Image.LANCZOS).save(sys.argv[1], quality=92)
print("wrote", sys.argv[1])
