#!/usr/bin/env python3
"""Build the README pictures from the sources in this directory.

    python3 assets/readme/src/build.py --fonts <dir> [name ...]

Two kinds of source:

  * A diagram is plain SVG with live text, one pair per figure
    (<name>-light.svg, <name>-dark.svg). GitHub shows a README image without
    loading web fonts, so the text cannot stay text: each one is written to
    assets/readme/<name>-<theme>.svg with every glyph turned into an outline.
  * The logo is logo.png, the boot drawn in characters in two inks on white.
    It is written to assets/readme/logo-light.png and logo-dark.png on a
    transparent background, the dark one in inks that read on a dark page.

<dir> holds the three open-licence families the project website uses, as
downloaded from Google Fonts: PlayfairDisplay-{400,700,900}.ttf,
SpaceMono-{400,700}.ttf and Inter-{400,500}.ttf. They are not kept in the
repository. The script needs Google Chrome, pdftocairo (poppler) and Pillow.
"""
import argparse
import pathlib
import re
import subprocess
import tempfile

from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FACES = [("Playfair Display", 400), ("Playfair Display", 700), ("Playfair Display", 900),
         ("Space Mono", 400), ("Space Mono", 700), ("Inter", 400), ("Inter", 500)]
# The logo's two inks as drawn, and what each becomes on a light and on a dark page.
LOGO_INKS = [(26, 26, 46), (37, 99, 235)]
LOGO_THEMES = {"light": [(26, 26, 46), (37, 99, 235)], "dark": [(226, 232, 240), (96, 165, 250)]}
LOGO_SIZE = 512


def page(svg: str, fonts: pathlib.Path) -> str:
    width, height = map(float, re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
    faces = "".join(
        f"@font-face{{font-family:'{family}';font-weight:{weight};"
        f"src:url('file://{fonts}/{family.replace(' ', '')}-{weight}.ttf')}}"
        for family, weight in FACES)
    body = re.sub(r"<\?xml[^>]*\?>", "", svg)
    return (f"<!doctype html><meta charset=utf-8><base href='file://{HERE}/'>"
            f"<style>{faces}@page{{size:{width}px {height}px;margin:0}}"
            f"html,body{{margin:0;padding:0;background:transparent}}"
            f"svg{{display:block;width:{width}px;height:{height}px}}</style>{body}")


def diagram(source: pathlib.Path, fonts: pathlib.Path) -> pathlib.Path:
    target = OUT / f"{source.stem}.svg"
    with tempfile.TemporaryDirectory() as directory:
        tmp = pathlib.Path(directory)
        (tmp / "page.html").write_text(page(source.read_text(), fonts))
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        "--allow-file-access-from-files", f"--user-data-dir={tmp}/profile",
                        "--virtual-time-budget=4000", "--no-pdf-header-footer",
                        f"--print-to-pdf={tmp}/page.pdf", f"file://{tmp}/page.html"],
                       check=True, capture_output=True)
        subprocess.run(["pdftocairo", "-svg", "-f", "1", "-l", "1",
                        str(tmp / "page.pdf"), str(target)], check=True)
    svg = target.read_text()
    if "<text" in svg or "<image" in svg:
        raise SystemExit(f"{target.name}: text or a picture survived; it is not fully outlined")
    return target


def logo() -> list[pathlib.Path]:
    """Lift each ink off the white ground: a pixel is one ink at some opacity."""
    source = Image.open(HERE / "logo.png").convert("RGB")
    width, height = source.size
    ink_of, alpha = bytearray(width * height), bytearray(width * height)
    spans = [tuple(255 - channel for channel in ink) for ink in LOGO_INKS]
    for index, pixel in enumerate(source.get_flattened_data()):
        gone = tuple(255 - channel for channel in pixel)
        best = None
        for ink, span in enumerate(spans):
            share = sum(g * s for g, s in zip(gone, span)) / sum(s * s for s in span)
            share = min(1.0, max(0.0, share))
            miss = sum((g - share * s) ** 2 for g, s in zip(gone, span))
            if best is None or miss < best[0]:
                best = (miss, ink, share)
        ink_of[index], alpha[index] = best[1], round(best[2] * 255)
    mask = Image.frombytes("L", (width, height), bytes(alpha))
    left, top, right, bottom = mask.point(lambda a: 255 if a > 24 else 0).getbbox()
    side = round(max(right - left, bottom - top) * 1.12)
    targets = []
    for theme, inks in LOGO_THEMES.items():
        flat = bytearray()
        for ink, opacity in zip(ink_of, alpha):
            flat += bytes(inks[ink]) + bytes([opacity])
        drawn = Image.frombytes("RGBA", (width, height), bytes(flat)).crop((left, top, right, bottom))
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(drawn, ((side - drawn.width) // 2, (side - drawn.height) // 2))
        target = OUT / f"logo-{theme}.png"
        small = square.resize((LOGO_SIZE, LOGO_SIZE), Image.LANCZOS)
        # The characters are thin once scaled down; extra opacity keeps them readable at logo size.
        small.putalpha(small.getchannel("A").point(lambda a: round((a / 255) ** 0.6 * 255)))
        small.quantize(colors=64, method=Image.Quantize.FASTOCTREE).save(target, optimize=True)
        targets.append(target)
    return targets


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fonts", type=pathlib.Path, help="needed for the diagrams, not for the logo")
    parser.add_argument("names", nargs="*", help="figure names, or 'logo'; default is everything here")
    args = parser.parse_args()
    sources = sorted(HERE.glob("*-light.svg")) + sorted(HERE.glob("*-dark.svg"))
    sources = [s for s in sources if not args.names or s.stem.rsplit("-", 1)[0] in args.names]
    built = []
    if sources:
        if args.fonts is None:
            raise SystemExit("--fonts <dir> is needed to build a diagram")
        fonts = args.fonts.resolve()
        missing = [f"{family.replace(' ', '')}-{weight}.ttf" for family, weight in FACES
                   if not (fonts / f"{family.replace(' ', '')}-{weight}.ttf").is_file()]
        if missing:
            raise SystemExit(f"missing in {fonts}: {', '.join(missing)}")
        built += [diagram(source, fonts) for source in sources]
    if not args.names or "logo" in args.names:
        built += logo()
    for target in built:
        print(f"{target.relative_to(OUT.parent.parent)}  {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
