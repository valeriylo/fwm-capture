"""Generate a simple spectral scan app icon without additional build tools."""
from pathlib import Path

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
(root / "build" / "macos").mkdir(parents=True, exist_ok=True)
image = Image.new("RGBA", (1024, 1024))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((64, 64, 960, 960), radius=190, fill="#101820")
colors = ["#7b6cff", "#508bff", "#43c2de", "#47d5b0", "#b6df70", "#f3b85b"]
for i, color in enumerate(colors):
    x = 224 + i * 100
    draw.rounded_rectangle((x, 260 + i * 20, x + 64, 744 - i * 20), radius=24, fill=color)
draw.line((184, 512, 840, 512), fill="white", width=16)
image.save(root / "build" / "macos" / "CSBS.icns", format="ICNS")
