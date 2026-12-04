"""Contact sheet: rows are styles, columns are subjects, one sheet per display type."""
import os, sys
from PIL import Image, ImageDraw
prev, out = sys.argv[1], sys.argv[2]
subjects = ["lighthouse", "fox", "cafe"]
styles = ["HQ-1024-640-h", "HQ-1024-640-h+hint", "illustration", "pop-art", "aquarelle", "anime",
          "pixel-art", "oldphoto", "photorealistic-1", "standard-2", "baroque"]
W, H, L = 400, 240, 190
for kind in ["screen", "spectra6", "7colour", "bw"]:
    sheet = Image.new("RGB", (L + W * 3, H * len(styles)), "white")
    d = ImageDraw.Draw(sheet)
    for r, st in enumerate(styles):
        d.text((8, r * H + H // 2), st, fill="black")
        for c, su in enumerate(subjects):
            p = os.path.join(prev, f"{su}__{st}__{kind}.png")
            if os.path.exists(p):
                sheet.paste(Image.open(p).resize((W, H), Image.BOX), (L + c * W, r * H))
    sheet.save(os.path.join(out, f"sheet_{kind}.png"))
