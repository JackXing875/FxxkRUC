"""画出所有图标：红笔打的勾，下面两道杠。

图标只在这里定义一次，改了形状就重新运行一遍（需要 Pillow）::

    pip install pillow
    python packaging/icons.py
"""

from __future__ import annotations

import io
import itertools
import math
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src/ruc_score/web/static"
TOP, BOTTOM = (0xB3, 0x58, 0x3A), (0x9C, 0x45, 0x29)
INK = (0xFA, 0xF9, 0xF5)
DOT = (0xFF, 0xB4, 0x2E)

WIZARD = ((202, 386, 58), (269, 515, 77), (336, 643, 97), (430, 824, 124))
"""安装程序里的两张图，屏幕缩放 100%、125%、150%、200% 时各多大。"""

Point = tuple[float, float]


@dataclass(frozen=True)
class Shape:
    """一种画法，单位是 ``size`` 分之一边长。"""

    size: float
    corner: float
    tick: tuple[Point, Point, Point]
    tick_width: float
    lines: tuple[tuple[Point, Point], tuple[Point, Point]]
    line_width: float
    dot: tuple[float, float, float]
    """有新成绩时右下角的圆点：圆心和半径。"""
    gap: float
    """圆点周围空出来的一圈。"""


FULL = Shape(
    size=64,
    corner=14.5,
    tick=((17, 27.5), (27.2, 38), (47.5, 13.5)),
    tick_width=6.2,
    lines=(((16.5, 48.6), (47.5, 46.4)), ((20, 55.4), (45, 53.6))),
    line_width=3.2,
    dot=(51.5, 51.5, 11),
    gap=3.5,
)
# 托盘和标题栏里只有十几个像素。两道杠放平，落在整像素上，才不会糊成一片
HINTED = {
    16: Shape(
        size=16,
        corner=3.4,
        tick=((4.1, 6.2), (6.8, 8.9), (12, 2.9)),
        tick_width=2,
        lines=(((4, 11.5), (12, 11.5)), ((5, 13.5), (11, 13.5))),
        line_width=1,
        dot=(12.5, 12.5, 3.5),
        gap=1,
    ),
    20: Shape(
        size=20,
        corner=4.4,
        tick=((5.2, 8.2), (8.5, 11.4), (15, 3.8)),
        tick_width=2.4,
        lines=(((5, 14.5), (15, 14.5)), ((6.5, 16.5), (14, 16.5))),
        line_width=1,
        dot=(15.5, 15.5, 4.5),
        gap=1,
    ),
    24: Shape(
        size=24,
        corner=5.2,
        tick=((6.3, 10), (10.2, 13.9), (17.9, 4.8)),
        tick_width=2.7,
        lines=(((6, 17.5), (18, 17.5)), ((7.5, 20.5), (17, 20.5))),
        line_width=1.2,
        dot=(19, 19, 5),
        gap=1.5,
    ),
}


def draw(size: int, *, news: bool = False, full_bleed: bool = False) -> Image.Image:
    """画成 ``size`` 像素见方的图。先放大画，再缩小，边缘就是平滑的。"""
    shape = FULL if full_bleed else HINTED.get(size, FULL)
    zoom = 16 if size < 64 else 6
    side = size * zoom
    unit = side / shape.size

    art = Image.new("RGB", (side, side))
    pen = ImageDraw.Draw(art)
    for y in range(side):
        ratio = y / (side - 1)
        pen.line(
            [(0, y), (side, y)],
            fill=tuple(round(a + (b - a) * ratio) for a, b in zip(TOP, BOTTOM, strict=True)),
        )

    # 主屏幕图标由系统裁圆角。笔画收进中心直径 80% 的安全区，底色铺满四角。
    def stroke(points: tuple[Point, ...], width: float) -> None:
        if full_bleed:
            points = tuple((32 + (x - 32) * 0.88, 32 + (y - 34) * 0.88) for x, y in points)
            width *= 0.88
        _stroke(pen, points, width, unit)

    stroke(shape.tick, shape.tick_width)
    for line in shape.lines:
        stroke(line, shape.line_width)
    if full_bleed:
        return art.resize((size, size), Image.Resampling.BOX)

    mask = Image.new("L", (side, side))
    cut = ImageDraw.Draw(mask)
    cut.rounded_rectangle([0, 0, side - 1, side - 1], radius=shape.corner * unit, fill=255)
    if news:
        x, y, radius = shape.dot
        _circle(cut, (x, y), radius + shape.gap, unit, 0)
        _circle(cut, (x, y), radius, unit, 255)
        _circle(pen, (x, y), radius + shape.gap / 2, unit, DOT)

    art.putalpha(mask)
    # 先乘上透明度再缩小，边缘才不会混进底色
    return art.convert("RGBa").resize((size, size), Image.Resampling.BOX).convert("RGBA")


def _stroke(pen: ImageDraw.ImageDraw, points: tuple[Point, ...], width: float, unit: float) -> None:
    for start, end in itertools.pairwise(points):
        length = math.dist(start, end)
        dx = -(end[1] - start[1]) / length * width / 2
        dy = (end[0] - start[0]) / length * width / 2
        corners = [
            (start[0] + dx, start[1] + dy),
            (end[0] + dx, end[1] + dy),
            (end[0] - dx, end[1] - dy),
            (start[0] - dx, start[1] - dy),
        ]
        pen.polygon([(x * unit, y * unit) for x, y in corners], fill=INK)
    for point in points:
        _circle(pen, point, width / 2, unit, INK)


def _circle(
    pen: ImageDraw.ImageDraw, center: Point, radius: float, unit: float, fill: tuple[int, ...] | int
) -> None:
    x, y = center[0] * unit, center[1] * unit
    reach = radius * unit
    pen.ellipse([x - reach, y - reach, x + reach, y + reach], fill=fill)


def svg(*, news: bool = False) -> str:
    """网页标签上的图标。"""

    def path(points: tuple[Point, ...], width: float) -> str:
        steps = "L".join(f"{x:g} {y:g}" for x, y in points)
        return f'<path d="M{steps}" stroke-width="{width:g}"/>'

    top, bottom, ink, dot = ("#" + bytes(c).hex() for c in (TOP, BOTTOM, INK, DOT))
    x, y, radius = FULL.dot
    clip = ""
    badge = ""
    if news:
        clip = ' mask="url(#gap)"'
        badge = (
            f'  <mask id="gap"><path d="M0 0h64v64H0z" fill="#fff"/>'
            f'<circle cx="{x:g}" cy="{y:g}" r="{radius + FULL.gap:g}"/></mask>\n'
            f'  <circle cx="{x:g}" cy="{y:g}" r="{radius:g}" fill="{dot}"/>\n'
        )
    strokes = path(FULL.tick, FULL.tick_width) + "".join(
        path(line, FULL.line_width) for line in FULL.lines
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">\n'
        f"  <title>RUC-Score{'，有新成绩' if news else ''}</title>\n"
        '  <linearGradient id="red" x1="0" y1="0" x2="0" y2="1">'
        f'<stop stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/></linearGradient>\n'
        f"{badge}"
        f"  <g{clip}>\n"
        f'    <rect width="64" height="64" rx="{FULL.corner:g}" fill="url(#red)"/>\n'
        f'    <g fill="none" stroke="{ink}" stroke-linecap="round" stroke-linejoin="round">'
        f"{strokes}</g>\n"
        "  </g>\n"
        "</svg>\n"
    )


def ico(images: list[Image.Image]) -> bytes:
    """打包成 .ico。256 像素的用 PNG，其余用位图，老一些的程序只认位图。"""
    header = struct.pack("<HHH", 0, 1, len(images))
    entries, blobs = b"", b""
    offset = len(header) + 16 * len(images)
    for image in images:
        side = image.width
        if side >= 256:
            stream = io.BytesIO()
            image.save(stream, "PNG", optimize=True)
            blob = stream.getvalue()
        else:
            pixels = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
            blank_mask = bytes((side + 31) // 32 * 4 * side)
            blob = struct.pack("<IiiHHIIiiII", 40, side, side * 2, 1, 32, 0, 0, 0, 0, 0, 0)
            blob += pixels + blank_mask
        entries += struct.pack("<BBBBHHII", side % 256, side % 256, 0, 0, 1, 32, len(blob), offset)
        blobs += blob
        offset += len(blob)
    return header + entries + blobs


def mobile_icons() -> None:
    """主屏幕和网页应用清单用的图标。"""
    for side in (192, 512):
        draw(side).save(STATIC / f"icon-{side}.png", optimize=True)
    draw(180, full_bleed=True).save(STATIC / "apple-touch-icon.png", optimize=True)
    draw(512, full_bleed=True).save(STATIC / "icon-maskable-512.png", optimize=True)


def main() -> None:
    mobile_icons()
    tray = [16, 20, 24, 32, 40, 48]
    desktop = ROOT / "src/ruc_score/desktop"
    (desktop / "app.ico").write_bytes(ico([draw(n) for n in [*tray, 64, 96, 128, 256]]))
    (desktop / "news.ico").write_bytes(ico([draw(n, news=True) for n in tray]))
    for width, height, small in WIZARD:
        for name, area, side, top in (
            (f"page-{width}", (width, height), round(width * 0.4), round(height * 0.13)),
            (f"icon-{small}", (small, small), round(small * 0.62), round(small * 0.19)),
        ):
            picture = Image.new("RGBA", area)
            picture.paste(draw(side), ((area[0] - side) // 2, top))
            picture.save(ROOT / f"packaging/wizard/{name}.png", optimize=True)
    (STATIC / "icon.svg").write_text(svg(), encoding="utf-8", newline="\n")
    (STATIC / "icon-news.svg").write_text(svg(news=True), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
