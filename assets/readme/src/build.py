#!/usr/bin/env python3
"""Build the README pictures from the sources in this directory.

    python3 assets/readme/src/build.py --fonts <dir> [name ...]

Two kinds of source:

  * A diagram is plain SVG with live text, one pair per figure
    (<name>-light.svg, <name>-dark.svg). GitHub shows a README image without
    loading web fonts, so the text cannot stay text: each one is written to
    assets/readme/<name>-<theme>.svg with every glyph turned into an outline.
  * The logo is logo.png, the first step on the Moon drawn in characters, a
    round picture on a white square. It is written to assets/readme/logo.png
    cut to the circle, with a transparent background.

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

from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FACES = [("Playfair Display", 400), ("Playfair Display", 700), ("Playfair Display", 900),
         ("Space Mono", 400), ("Space Mono", 700), ("Inter", 400), ("Inter", 500)]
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
    """Cut the round picture out of its white square, so it sits on any page colour."""
    source = Image.open(HERE / "logo.png").convert("RGB")
    left, top, right, bottom = source.convert("L").point(lambda v: 255 if v < 235 else 0).getbbox()
    centre_x, centre_y = (left + right) / 2, (top + bottom) / 2
    radius = min(right - left, bottom - top) / 2 - 6  # inside the drawn edge, which is not quite round
    scale = 3  # cut at three times the size, then scale down, for a smooth edge
    large = source.resize((source.width * scale, source.height * scale), Image.LANCZOS)
    mask = Image.new("L", large.size, 0)
    box = [round((c - radius) * scale) for c in (centre_x, centre_y)] + \
          [round((c + radius) * scale) for c in (centre_x, centre_y)]
    ImageDraw.Draw(mask).ellipse(box, fill=255)
    cut = Image.new("RGBA", large.size, (0, 0, 0, 0))
    cut.paste(large, (0, 0), mask)
    target = OUT / "logo.png"
    small = cut.crop(box).resize((LOGO_SIZE, LOGO_SIZE), Image.LANCZOS)
    small.quantize(colors=128, method=Image.Quantize.FASTOCTREE).save(target, optimize=True)
    return [target]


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
