"""Compare a reference PNG with an Agent export in physical units."""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageChops


def measure(path):
    with Image.open(path) as image:
        if not image.info.get("dpi"):
            raise ValueError(f"Missing PNG resolution metadata: {path}")
        dx, dy = image.info["dpi"]
        rgb = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        r, g, b = rgb.split()
        darkest = ImageChops.darker(r, ImageChops.darker(g, b))
        bounds = darkest.point(lambda value: 255 if value < 240 else 0).getbbox()
        if not bounds:
            raise ValueError(f"No visible content: {path}")
        x0, y0, x1, y1 = bounds
        return dict(width=image.width * 2.54 / dx, height=image.height * 2.54 / dy,
                    left=x0 * 2.54 / dx, right=(image.width - x1) * 2.54 / dx,
                    top=y0 * 2.54 / dy, bottom=(image.height - y1) * 2.54 / dy)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("--tolerance-cm", type=float, default=0.05)
    args = parser.parse_args()
    ref, actual = measure(args.reference), measure(args.export)
    delta = {k: actual[k] - ref[k] for k in ref}
    failures = [k for k, value in delta.items() if abs(value) > args.tolerance_cm]
    print(json.dumps(dict(reference_cm=ref, export_cm=actual, delta_cm=delta, failures=failures)))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
