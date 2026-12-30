# -*- coding: utf-8 -*-
"""生成 LTX GIF 动图小工具的图标（与 Obsidian Jade 主题一致）
设计：墨绿圆角方块 + 层叠帧卡片（代表多帧动图）+ 亮玉播放三角 + GIF 字标
输出：gui/assets/gif-tool.ico（多尺寸）、gui/assets/gif-tool.png（512 预览）
"""
import os
from PIL import Image, ImageDraw, ImageFont

SIZE = 512

def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))

def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m

def draw_icon(size=SIZE):
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGB", (1, size))
    gd = ImageDraw.Draw(grad)
    top, bot = (18, 96, 86), (8, 46, 42)
    for y in range(size):
        gd.point((0, y), fill=lerp(top, bot, y / max(1, size - 1)))
    im.paste(grad.resize((size, size)), (0, 0))
    im.putalpha(rounded_mask(size, int(size * 0.22)))
    d = ImageDraw.Draw(im)

    # 内描边高光
    hi = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        (int(size * 0.03), int(size * 0.03), int(size * 0.97), int(size * 0.97)),
        radius=int(size * 0.20), outline=(255, 255, 255, 28), width=max(2, int(size * 0.012)))
    im.alpha_composite(hi)

    # 层叠的帧卡片（后面两张浅色描边错位，正面一张实心）
    r = int(size * 0.045)
    for dx, dy, fill, outline in (
        (0.19, 0.16, None, (120, 220, 205, 110)),
        (0.135, 0.115, None, (160, 235, 220, 150)),
    ):
        d.rounded_rectangle((size * dx, size * dy, size * (dx + 0.60), size * (dy + 0.50)),
                            radius=r, outline=outline, width=max(3, int(size * 0.012)))
    x0, y0, x1, y1 = size * 0.09, size * 0.08, size * 0.70, size * 0.58
    d.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=(53, 214, 181, 255))

    # 播放三角（深墨色）
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    s = size * 0.115
    d.polygon([(cx - s * 0.7, cy - s), (cx - s * 0.7, cy + s), (cx + s * 0.95, cy)], fill=(3, 33, 29, 255))

    # 底部 GIF 字标
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", int(size * 0.145))
    except Exception:
        font = ImageFont.load_default()
    d.text((size * 0.10, size * 0.66), "GIF", font=font, fill=(240, 251, 248, 255))
    # 底部淡青短线
    d.rounded_rectangle((size * 0.10, size * 0.845, size * 0.42, size * 0.862),
                        radius=size * 0.008, fill=(120, 220, 205, 200))
    return im

if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    assets = os.path.join(here, "gui", "assets")
    os.makedirs(assets, exist_ok=True)
    big = draw_icon()
    big.save(os.path.join(assets, "gif-tool.png"))
    sizes = [16, 24, 32, 48, 64, 128, 256]
    ico = os.path.join(assets, "gif-tool.ico")
    big.resize((256, 256), Image.LANCZOS).save(ico, format="ICO", sizes=[(s, s) for s in sizes])
    print("icon saved:", ico, os.path.getsize(ico))
