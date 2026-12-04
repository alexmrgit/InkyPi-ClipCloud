"""Draws the plugin icon in InkyPi's style: black line art on a transparent background."""
import sys
from PIL import Image, ImageDraw

S = 2048
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
k = (0, 0, 0, 255)
w = 96
# cloud outline: three circles and a flat base, drawn as filled black then hollowed
def cloud(draw, fill, grow):
    for cx, cy, r in [(640, 980, 330), (1060, 760, 430), (1460, 1020, 300)]:
        draw.ellipse((cx - r - grow, cy - r - grow, cx + r + grow, cy + r + grow), fill=fill)
    draw.rounded_rectangle((310 - grow, 980 - grow, 1760 + grow, 1320 + grow), radius=170 + grow, fill=fill)
cloud(d, k, w // 2)
cloud(d, (0, 0, 0, 0), -w // 2)
# picture frame in front of the cloud, lower right
x0, y0, x1, y1 = 980, 1080, 1840, 1780
d.rectangle((x0 - 40, y0 - 40, x1 + 40, y1 + 40), fill=(0, 0, 0, 0))
d.rectangle((x0, y0, x1, y1), outline=k, width=w)
d.polygon([(x0 + 70, y1 - 70), (x0 + 330, y0 + 330), (x0 + 520, y1 - 230), (x0 + 640, y0 + 430), (x1 - 70, y1 - 70)], fill=k)
d.ellipse((x1 - 300, y0 + 110, x1 - 140, y0 + 270), fill=k)
# sparkle, upper left
cx, cy, a, b = 330, 420, 230, 60
d.polygon([(cx, cy - a), (cx + b, cy - b), (cx + a, cy), (cx + b, cy + b), (cx, cy + a), (cx - b, cy + b), (cx - a, cy), (cx - b, cy - b)], fill=k)
im.resize((512, 512), Image.LANCZOS).save(sys.argv[1])
