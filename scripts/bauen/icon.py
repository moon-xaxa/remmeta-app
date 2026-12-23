"""Schreibt das Programmsymbol (kleines r mit abgelöstem Punkt) in allen Formaten. Nur nötig, wenn es sich ändert.

    .venv\\Scripts\\python scripts/bauen/icon.py

    src/remmeta/ui/icon/remmeta.svg   Seitenleiste und Anleitung
    src/remmeta/ui/icon/remmeta.ico   Windows: Fenster, Taskleiste, Rechtsklick-Menü
    src/remmeta/ui/icon/remmeta.png   Linux: Fenster
    scripts/bauen/remmeta.icns        macOS: App (mit dem dort üblichen Rand)
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
ICONS = ROOT / "src" / "remmeta" / "ui" / "icon"
ICNS = Path(__file__).with_name("remmeta.icns")

# Maße in einem Feld von 236 × 236
SIZE, RADIUS = 236, 54
BLUE, WHITE, LIGHT = "#023e8a", "#ffffff", "#48cae4"
STEM = (57, 56, 93, 182)  # links, oben, rechts, unten
STEM_RADIUS = 7
ARM = ((75, 136), (75, 96), (95, 74), (131, 74))  # Bézierkurve
ARM_WIDTH = 36
DOT = (167, 74, 20)  # Mitte, Radius
MAC_TILE = 824 / 1024  # Anteil der Kachel an der Bildbreite laut Apple


def svg() -> str:
    x0, y0, x1, y1 = STEM
    (ax, ay), *rest = ARM
    curve = " ".join(f"{x} {y}" for x, y in rest)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}">'
            f'<rect width="{SIZE}" height="{SIZE}" rx="{RADIUS}" fill="{BLUE}"/>'
            f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" rx="{STEM_RADIUS}" fill="{WHITE}"/>'
            f'<path d="M{ax} {ay}C{curve}" fill="none" stroke="{WHITE}" stroke-width="{ARM_WIDTH}"/>'
            f'<circle cx="{DOT[0]}" cy="{DOT[1]}" r="{DOT[2]}" fill="{LIGHT}"/></svg>\n')


def arm_outline(steps: int = 200) -> list[tuple[float, float]]:
    """Umriss der Kurve mit ihrer Strichbreite (Pillow zeichnet keine Bézierkurven)."""
    p0, p1, p2, p3 = ARM
    left, right = [], []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        x, y = (u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d for a, b, c, d in zip(p0, p1, p2, p3))
        dx, dy = (3 * u * u * (b - a) + 6 * u * t * (c - b) + 3 * t * t * (d - c) for a, b, c, d in zip(p0, p1, p2, p3))
        scale = ARM_WIDTH / 2 / (dx * dx + dy * dy) ** 0.5
        left.append((x - dy * scale, y + dx * scale))
        right.append((x + dy * scale, y - dx * scale))
    return left + right[::-1]


def draw(pixels: int, tile: float = 1.0) -> Image.Image:
    """Achtfach größer zeichnen und verkleinern: glatte Kanten."""
    big = pixels * 8
    f = big * tile / SIZE
    off = big * (1 - tile) / 2
    img = Image.new("RGBA", (big, big))
    d = ImageDraw.Draw(img)

    def box(x0: float, y0: float, x1: float, y1: float) -> tuple[float, ...]:
        return off + x0 * f, off + y0 * f, off + x1 * f - 1, off + y1 * f - 1

    d.rounded_rectangle(box(0, 0, SIZE, SIZE), RADIUS * f, BLUE)
    d.rounded_rectangle(box(*STEM), STEM_RADIUS * f, WHITE)
    d.polygon([(off + x * f, off + y * f) for x, y in arm_outline()], WHITE)
    x, y, r = DOT
    d.ellipse(box(x - r, y - r, x + r, y + r), LIGHT)
    return img.resize((pixels, pixels), Image.Resampling.BOX)


def main() -> int:
    ICONS.mkdir(exist_ok=True)
    (ICONS / "remmeta.svg").write_text(svg(), "utf-8", newline="\n")
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = [draw(n) for n in sizes]
    # bmp: das Fenster (Windows Forms) liest PNG-Bilder in einer ICO-Datei falsch
    images[-1].save(ICONS / "remmeta.ico", sizes=[(n, n) for n in sizes], append_images=images[:-1], bitmap_format="bmp")
    images[-1].save(ICONS / "remmeta.png", optimize=True)
    mac = [draw(n, MAC_TILE) for n in (32, 64, 128, 256, 512, 1024)]
    mac[-1].save(ICNS, append_images=mac[:-1])
    for path in (*sorted(ICONS.iterdir()), ICNS):
        print(f"{path.relative_to(ROOT)}  {path.stat().st_size / 1000:.0f} kB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
