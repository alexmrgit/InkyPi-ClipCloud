"""Shows how a picture looks on e-ink after InkyPi's own pipeline.

Steps are the same as on a real InkyPi: the plugin fits the picture to the screen,
InkyPi's DisplayManager runs resize_image and apply_image_enhancement,
then the display driver dithers it:
- Inky Impression 7.3" Spectra 6 (inky.inky_e673, set_image with saturation 0.5)
- Inky Impression 7-colour (inky.inky_ac073tc1a, set_image with saturation 0.5)
- Waveshare black and white panels (image.convert("1"), Floyd-Steinberg, as in their getbuffer)
The dithered result is drawn with the same palette the driver used.

Usage: python eink_preview.py INKYPI_SRC OUT_DIR image [image ...]
"""
import os
import sys
import types

import numpy
from PIL import Image

src, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, src)
os.makedirs(out, exist_ok=True)

# The inky drivers import GPIO libraries at module level; they are not used by set_image.
for name in ("gpiod", "gpiod.line", "gpiodevice", "spidev", "smbus2"):
    mod = types.ModuleType(name)
    mod.__path__ = []
    sys.modules[name] = mod
line = sys.modules["gpiod.line"]
for attr in ("Bias", "Direction", "Edge", "Value"):
    setattr(line, attr, type(attr, (), {"__getattr__": lambda self, n: None})())
sys.modules["gpiod"].line = line

from inky.inky_e673 import Inky as Spectra6  # noqa: E402
from inky.inky_ac073tc1a import Inky as Colour7  # noqa: E402
from utils.image_utils import resize_image, apply_image_enhancement  # noqa: E402

SIZE = (800, 480)


def driver_preview(cls, img, saturation=0.5):
    d = cls.__new__(cls)
    d.width, d.height = SIZE
    d.cols, d.rows = SIZE
    d.set_image(img, saturation=saturation)
    pal = d._palette_blend(saturation)
    n = len(pal) // 3
    colors = numpy.array(pal, dtype=numpy.uint8).reshape((n, 3))
    buf = numpy.array(d.buf)
    if cls is Spectra6:  # driver remaps 0,1,2,3,4,5 -> 0,1,2,3,5,6
        inv = numpy.zeros(7, dtype=numpy.uint8)
        for i, native in enumerate([0, 1, 2, 3, 5, 6]):
            inv[native] = i
        buf = inv[buf]
    return Image.fromarray(colors[buf.clip(0, n - 1)].reshape((SIZE[1], SIZE[0], 3)), "RGB")


def pipeline(path):
    img = Image.open(path).convert("RGB")
    img = resize_image(img, SIZE, [])            # DisplayManager.display_image
    img = apply_image_enhancement(img, {})       # default image settings
    return img


for path in sys.argv[3:]:
    base = os.path.splitext(os.path.basename(path))[0]
    img = pipeline(path)
    img.save(os.path.join(out, base + "__screen.png"))
    driver_preview(Spectra6, img).save(os.path.join(out, base + "__spectra6.png"))
    driver_preview(Colour7, img).save(os.path.join(out, base + "__7colour.png"))
    img.convert("L").convert("1").convert("RGB").save(os.path.join(out, base + "__bw.png"))
    print("ok", base)
