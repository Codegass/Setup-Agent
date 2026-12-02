#!/usr/bin/env python3
"""Build the README figures from the sources in this directory.

    python3 assets/readme/src/build.py --fonts <dir> [name ...]

Sources are plain SVG with live text, one pair per figure
(<name>-light.svg, <name>-dark.svg). GitHub shows a README image without
loading web fonts, so the text cannot stay text:

  * a diagram is written to assets/readme/<name>-<theme>.svg with every
    glyph turned into an outline;
  * a figure listed in RASTER holds a picture, and is written to
    assets/readme/<name>-<theme>.webp at twice its size.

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
RASTER = {"hero"}
FACES = [("Playfair Display", 400), ("Playfair Display", 700), ("Playfair Display", 900),
         ("Space Mono", 400), ("Space Mono", 700), ("Inter", 400), ("Inter", 500)]


def page(svg: str, fonts: pathlib.Path) -> tuple[str, float, float]:
    width, height = map(float, re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
    faces = "".join(
        f"@font-face{{font-family:'{family}';font-weight:{weight};"
        f"src:url('file://{fonts}/{family.replace(' ', '')}-{weight}.ttf')}}"
        for family, weight in FACES)
    body = re.sub(r"<\?xml[^>]*\?>", "", svg)
    html = (f"<!doctype html><meta charset=utf-8><base href='file://{HERE}/'>"
            f"<style>{faces}@page{{size:{width}px {height}px;margin:0}}"
            f"html,body{{margin:0;padding:0;background:transparent}}"
            f"svg{{display:block;width:{width}px;height:{height}px}}</style>{body}")
    return html, width, height


def chrome(tmp: pathlib.Path, *flags: str) -> None:
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--allow-file-access-from-files",
                    f"--user-data-dir={tmp}/profile", "--virtual-time-budget=4000",
                    *flags, f"file://{tmp}/page.html"], check=True, capture_output=True)


def build(source: pathlib.Path, fonts: pathlib.Path) -> pathlib.Path:
    name = source.stem.rsplit("-", 1)[0]
    html, width, height = page(source.read_text(), fonts)
    with tempfile.TemporaryDirectory() as directory:
        tmp = pathlib.Path(directory)
        (tmp / "page.html").write_text(html)
        if name in RASTER:
            target = OUT / f"{source.stem}.webp"
            chrome(tmp, "--force-device-scale-factor=2",
                   f"--window-size={round(width)},{round(height)}", f"--screenshot={tmp}/page.png")
            Image.open(tmp / "page.png").convert("RGB").save(target, "WEBP", quality=92, method=6)
        else:
            target = OUT / f"{source.stem}.svg"
            chrome(tmp, "--no-pdf-header-footer", f"--print-to-pdf={tmp}/page.pdf")
            subprocess.run(["pdftocairo", "-svg", "-f", "1", "-l", "1",
                            str(tmp / "page.pdf"), str(target)], check=True)
            svg = target.read_text()
            if "<text" in svg or "<image" in svg:
                raise SystemExit(f"{target.name}: text or a picture survived; it is not fully outlined")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fonts", required=True, type=pathlib.Path)
    parser.add_argument("names", nargs="*", help="figure names; default is every source here")
    args = parser.parse_args()
    fonts = args.fonts.resolve()
    missing = [f"{family.replace(' ', '')}-{weight}.ttf" for family, weight in FACES
               if not (fonts / f"{family.replace(' ', '')}-{weight}.ttf").is_file()]
    if missing:
        raise SystemExit(f"missing in {fonts}: {', '.join(missing)}")
    sources = sorted(HERE.glob("*-light.svg")) + sorted(HERE.glob("*-dark.svg"))
    for source in sources:
        if args.names and source.stem.rsplit("-", 1)[0] not in args.names:
            continue
        target = build(source, fonts)
        print(f"{target.relative_to(OUT.parent.parent)}  {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
