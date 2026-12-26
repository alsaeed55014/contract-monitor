# -*- coding: utf-8 -*-
"""
Generate Android launcher icons & splash logo matching the web app's
2026 Luxury Executive Design System (#001F3F -> #000000 & #D4AF37 Gold).

Usage:
    python android_app/scripts/generate_icons.py
"""
import math
import os
from PIL import Image, ImageDraw, ImageFilter

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
RES_DIR = os.path.normpath(os.path.join(SCRIPT_DIR, "..", "app", "src", "main", "res"))

# Web app exact palette (from app.py)
NAVY_TOP_RIGHT = (0, 31, 63)       # #001F3F
PURE_BLACK = (5, 7, 11)            # #05070B
GOLD_LIGHT = (246, 224, 138)       # #F6E08A
GOLD_MAIN = (212, 175, 55)         # #D4AF37 (--luxury-gold)
GOLD_DEEP = (166, 124, 24)         # #A67C18 (--deep-gold)
SHIELD_INNER_TOP = (12, 22, 38)    # #0C1626
SHIELD_INNER_BOT = (6, 8, 13)      # #06080D

LAUNCHER_SIZES = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}

FOREGROUND_SIZES = {
    "mipmap-mdpi": 108,
    "mipmap-hdpi": 162,
    "mipmap-xhdpi": 216,
    "mipmap-xxhdpi": 324,
    "mipmap-xxxhdpi": 432,
}


def lerp_color(c1, c2, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


def make_radial_navy_bg(size: int) -> Image.Image:
    """Create the exact web app radial-gradient(circle at top right, #001F3F, #000000)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    pixels = img.load()
    cx = size * 0.85
    cy = size * 0.15
    max_dist = math.hypot(size * 0.95, size * 0.95)
    for y in range(size):
        dy = y - cy
        for x in range(size):
            dx = x - cx
            t = min(1.0, math.hypot(dx, dy) / max_dist)
            # Smooth easing for rich luxury depth
            t = t ** 0.88
            r, g, b = lerp_color(NAVY_TOP_RIGHT, PURE_BLACK, t)
            pixels[x, y] = (r, g, b, 255)
    return img


def make_gold_gradient(size: int) -> Image.Image:
    """Metallic luxury gold diagonal gradient."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pixels = img.load()
    for y in range(size):
        for x in range(size):
            t = (x * 0.35 + y * 0.65) / float(size)
            if t < 0.45:
                c = lerp_color(GOLD_LIGHT, GOLD_MAIN, t / 0.45)
            else:
                c = lerp_color(GOLD_MAIN, GOLD_DEEP, (t - 0.45) / 0.55)
            pixels[x, y] = (*c, 255)
    return img


def make_inner_shield_gradient(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pixels = img.load()
    for y in range(size):
        t = y / float(size)
        c = lerp_color(SHIELD_INNER_TOP, SHIELD_INNER_BOT, t)
        pixels[x, y] = (*c, 255) if (x := 0) == 0 else (*c, 255)
    # Faster row fill
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / float(size)
        c = lerp_color(SHIELD_INNER_TOP, SHIELD_INNER_BOT, t)
        draw.line([(0, y), (size, y)], fill=(*c, 255))
    return img


def shield_polygon(cx: float, cy: float, w: float, h: float):
    """Elegant executive shield contour."""
    top = cy - h * 0.50
    shoulder_y = cy - h * 0.34
    mid_y = cy + h * 0.06
    lower_y = cy + h * 0.33
    bottom = cy + h * 0.50
    return [
        (cx, top),
        (cx + w * 0.48, shoulder_y),
        (cx + w * 0.43, mid_y),
        (cx + w * 0.27, lower_y),
        (cx, bottom),
        (cx - w * 0.27, lower_y),
        (cx - w * 0.43, mid_y),
        (cx - w * 0.48, shoulder_y),
    ]


def draw_emblem(canvas_size: int = 1024, emblem_scale: float = 0.62) -> Image.Image:
    """Render crisp transparent luxury gold emblem (shield + check + crown accent)."""
    base = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    cx = canvas_size / 2.0
    cy = canvas_size / 2.0 + canvas_size * 0.02
    sw = canvas_size * emblem_scale * 0.88
    sh = canvas_size * emblem_scale * 1.00

    # 1. Soft golden outer glow
    glow_mask = Image.new("L", (canvas_size, canvas_size), 0)
    gd = ImageDraw.Draw(glow_mask)
    gd.polygon(shield_polygon(cx, cy, sw * 1.02, sh * 1.02), fill=150)
    glow_mask = glow_mask.filter(ImageFilter.GaussianBlur(radius=canvas_size * 0.032))
    glow_layer = Image.new("RGBA", (canvas_size, canvas_size), (*GOLD_MAIN, 0))
    glow_layer.putalpha(glow_mask)
    base = Image.alpha_composite(base, glow_layer)

    # 2. Outer metallic gold shield
    gold_grad = make_gold_gradient(canvas_size)
    outer_mask = Image.new("L", (canvas_size, canvas_size), 0)
    ImageDraw.Draw(outer_mask).polygon(shield_polygon(cx, cy, sw, sh), fill=255)
    # Crown diamond dot above apex
    dot_r = canvas_size * emblem_scale * 0.042
    dot_cy = cy - sh * 0.50 - dot_r * 1.65
    ImageDraw.Draw(outer_mask).ellipse(
        [cx - dot_r, dot_cy - dot_r, cx + dot_r, dot_cy + dot_r], fill=255
    )
    outer_gold = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    outer_gold.paste(gold_grad, (0, 0), outer_mask)
    base = Image.alpha_composite(base, outer_gold)

    # 3. Inner deep navy-black shield body
    inner_mask = Image.new("L", (canvas_size, canvas_size), 0)
    ImageDraw.Draw(inner_mask).polygon(shield_polygon(cx, cy, sw * 0.84, sh * 0.85), fill=255)
    inner_grad = make_inner_shield_gradient(canvas_size)
    inner_layer = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    inner_layer.paste(inner_grad, (0, 0), inner_mask)
    base = Image.alpha_composite(base, inner_layer)

    # 4. Inner luxury details: twin contract lines + bold golden checkmark
    detail_mask = Image.new("L", (canvas_size, canvas_size), 0)
    dd = ImageDraw.Draw(detail_mask)

    # Subtle contract bars at upper center
    bar1_w = sw * 0.40
    bar2_w = sw * 0.27
    bar_h = max(4, int(sw * 0.048))
    bar1_y = cy - sh * 0.20
    bar2_y = cy - sh * 0.09
    dd.rounded_rectangle(
        [cx - bar1_w / 2, bar1_y - bar_h / 2, cx + bar1_w / 2, bar1_y + bar_h / 2],
        radius=bar_h // 2,
        fill=200,
    )
    dd.rounded_rectangle(
        [cx - bar2_w / 2, bar2_y - bar_h / 2, cx + bar2_w / 2, bar2_y + bar_h / 2],
        radius=bar_h // 2,
        fill=145,
    )

    # Bold golden checkmark
    p1 = (cx - sw * 0.19, cy + sh * 0.09)
    p2 = (cx - sw * 0.04, cy + sh * 0.24)
    p3 = (cx + sw * 0.23, cy - sh * 0.02)
    stroke = max(8, int(sw * 0.095))
    dd.line([p1, p2, p3], fill=255, width=stroke, joint="curve")
    r_cap = stroke / 2.0
    for px, py in (p1, p2, p3):
        dd.ellipse([px - r_cap, py - r_cap, px + r_cap, py + r_cap], fill=255)

    detail_layer = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    detail_layer.paste(gold_grad, (0, 0), detail_mask)
    base = Image.alpha_composite(base, detail_layer)
    return base


def apply_rounded_mask(img: Image.Image, radius_ratio: float = 0.22) -> Image.Image:
    size = img.size[0]
    mask = Image.new("L", (size, size), 0)
    r = int(size * radius_ratio)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def apply_circle_mask(img: Image.Image) -> Image.Image:
    size = img.size[0]
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def main():
    print("Generating Android icons matching the Luxury Executive web theme...")
    bg_1024 = make_radial_navy_bg(1024)

    # Full icon (with slight inset gold rim)
    emblem_full = draw_emblem(1024, emblem_scale=0.68)
    full_square = Image.alpha_composite(bg_1024, emblem_full)

    # Subtle gold hairline border for legacy rounded/round icons
    border_img = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border_img)
    bd.rounded_rectangle([14, 14, 1009, 1009], radius=215, outline=(*GOLD_MAIN, 140), width=14)
    full_rounded = Image.alpha_composite(apply_rounded_mask(full_square, 0.22), border_img)

    circle_border = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    ImageDraw.Draw(circle_border).ellipse([14, 14, 1009, 1009], outline=(*GOLD_MAIN, 140), width=14)
    full_round = Image.alpha_composite(apply_circle_mask(full_square), circle_border)

    # Adaptive icon foreground (must sit inside central 66/108 = 61% safe zone)
    adaptive_fg_1024 = draw_emblem(1024, emblem_scale=0.52)

    # Splash logo (512x512 crisp transparent emblem)
    splash_512 = draw_emblem(1024, emblem_scale=0.78).resize((512, 512), Image.LANCZOS)
    drawable_dir = os.path.join(RES_DIR, "drawable")
    os.makedirs(drawable_dir, exist_ok=True)
    splash_512.save(os.path.join(drawable_dir, "splash_logo.png"), "PNG")

    for folder, px in LAUNCHER_SIZES.items():
        out_dir = os.path.join(RES_DIR, folder)
        os.makedirs(out_dir, exist_ok=True)
        full_rounded.resize((px, px), Image.LANCZOS).save(os.path.join(out_dir, "ic_launcher.png"), "PNG")
        full_round.resize((px, px), Image.LANCZOS).save(os.path.join(out_dir, "ic_launcher_round.png"), "PNG")

    for folder, px in FOREGROUND_SIZES.items():
        out_dir = os.path.join(RES_DIR, folder)
        os.makedirs(out_dir, exist_ok=True)
        adaptive_fg_1024.resize((px, px), Image.LANCZOS).save(
            os.path.join(out_dir, "ic_launcher_foreground.png"), "PNG"
        )

    print("Done! All mipmap icons and splash_logo.png generated successfully.")


if __name__ == "__main__":
    main()
