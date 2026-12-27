import io
import os
from PIL import Image, ImageDraw, ImageFont

COLOR_MAP = {
    "white": (255, 255, 255),
    "yellow": (255, 225, 55),
    "cyan": (0, 235, 255),
    "red": (255, 70, 70),
    "black": (15, 15, 15),
}

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]


def load_font(size: int):
    for path in FONT_PATHS:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def get_xy(pos: str, img_w: int, img_h: int, box_w: int, box_h: int, pad: int):
    if pos == "tl":
        return pad, pad
    if pos == "tr":
        return max(pad, img_w - box_w - pad), pad
    if pos == "bl":
        return pad, max(pad, img_h - box_h - pad)
    if pos == "center":
        return max(0, (img_w - box_w) // 2), max(0, (img_h - box_h) // 2)
    # default "br"
    return max(pad, img_w - box_w - pad), max(pad, img_h - box_h - pad)


def apply_watermark(base_bytes: bytes, wm_cfg: dict, logo_bytes: bytes = None) -> bytes:
    mode = wm_cfg.get("mode", "off")
    if mode == "off":
        return base_bytes

    base = Image.open(io.BytesIO(base_bytes)).convert("RGBA")
    w, h = base.size

    # Limit massive image resolution for fast RAM processing
    if max(w, h) > 1280:
        ratio = 1280 / max(w, h)
        base = base.resize((int(w * ratio), int(h * ratio)), Image.Resampling.LANCZOS)
        w, h = base.size

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    opacity_pct = wm_cfg.get("opacity", 75)
    alpha = max(30, min(255, int(255 * (opacity_pct / 100))))
    rgb = COLOR_MAP.get(wm_cfg.get("color", "white"), (255, 255, 255))
    pos = wm_cfg.get("position", "br")
    style = wm_cfg.get("style", "corner")
    scale = wm_cfg.get("size", 2)  # 1=Small, 2=Med, 3=Large
    wm_text = (wm_cfg.get("text") or "WATERMARK").strip()

    pad = max(12, int(min(w, h) * 0.03))
    scale_mult = {1: 0.032, 2: 0.048, 3: 0.068}.get(scale, 0.048)
    font_size = max(16, int(min(w, h) * scale_mult))
    font = load_font(font_size)

    # ---- 1. TEXT WATERMARK ----
    if mode in ("text", "both") and wm_text:
        bbox = draw.textbbox((0, 0), wm_text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

        if style == "banner":
            bar_h = th + pad * 2
            by = 0 if pos in ("tl", "tr") else h - bar_h
            bg_alpha = min(210, max(100, alpha))
            draw.rectangle([(0, by), (w, by + bar_h)], fill=(0, 0, 0, bg_alpha))
            tx = (w - tw) // 2
            ty = by + (bar_h - th) // 2 - bbox[1]
            draw.text((tx, ty), wm_text, font=font, fill=(*rgb, 255))

        elif style == "diagonal":
            txt_layer = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
            td = ImageDraw.Draw(txt_layer)
            big_font = load_font(max(24, int(font_size * 1.6)))
            bb = td.textbbox((0, 0), wm_text, font=big_font)
            btw, bth = bb[2] - bb[0], bb[3] - bb[1]
            cx, cy = w - btw // 2, h - bth // 2
            td.text((cx + 2, cy + 2), wm_text, font=big_font, fill=(0, 0, 0, int(alpha * 0.6)))
            td.text((cx, cy), wm_text, font=big_font, fill=(*rgb, alpha))
            rotated = txt_layer.rotate(30, resample=Image.Resampling.BICUBIC)
            cropped = rotated.crop((w // 2, h // 2, w // 2 + w, h // 2 + h))
            overlay = Image.alpha_composite(overlay, cropped)
            draw = ImageDraw.Draw(overlay)

        elif style == "tiled":
            tile_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            td = ImageDraw.Draw(tile_layer)
            step_x = max(tw + 60, w // 3)
            step_y = max(th + 60, h // 3)
            tile_alpha = max(40, int(alpha * 0.55))
            for y_i in range(pad, h, step_y):
                for x_i in range(pad, w, step_x):
                    td.text((x_i, y_i), wm_text, font=font, fill=(*rgb, tile_alpha))
            overlay = Image.alpha_composite(overlay, tile_layer)
            draw = ImageDraw.Draw(overlay)

        else:  # "corner" sleek badge
            bx_pad = max(10, int(font_size * 0.5))
            by_pad = max(6, int(font_size * 0.35))
            box_w, box_h = tw + bx_pad * 2, th + by_pad * 2
            bx, by = get_xy(pos, w, h, box_w, box_h, pad)
            radius = max(6, int(box_h * 0.25))
            bg_alpha = min(195, max(90, int(alpha * 0.85)))
            draw.rounded_rectangle(
                [(bx, by), (bx + box_w, by + box_h)],
                radius=radius,
                fill=(0, 0, 0, bg_alpha),
            )
            draw.text((bx + bx_pad, by + by_pad - bbox[1]), wm_text, font=font, fill=(*rgb, alpha))

    # ---- 2. LOGO WATERMARK ----
    if mode in ("logo", "both") and logo_bytes:
        try:
            logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
            target_ratio = {1: 0.14, 2: 0.22, 3: 0.32}.get(scale, 0.22)
            lw = max(40, int(w * target_ratio))
            lh = max(40, int(logo.height * (lw / logo.width)))
            logo = logo.resize((lw, lh), Image.Resampling.LANCZOS)

            # Apply opacity to logo alpha channel
            r, g, b, a = logo.split()
            a = a.point(lambda p: int(p * (alpha / 255)))
            logo = Image.merge("RGBA", (r, g, b, a))

            if style == "tiled" and mode == "logo":
                for y_i in range(pad, h, lh + 50):
                    for x_i in range(pad, w, lw + 50):
                        overlay.paste(logo, (x_i, y_i), logo)
            else:
                logo_pos = "tl" if (mode == "both" and pos == "br") else pos
                lx, ly = get_xy(logo_pos, w, h, lw, lh, pad)
                overlay.paste(logo, (lx, ly), logo)
        except Exception:
            pass

    final_img = Image.alpha_composite(base, overlay).convert("RGB")
    out = io.BytesIO()
    final_img.save(out, format="JPEG", quality=90, optimize=True)
    return out.getvalue()


def generate_preview_sample(wm_cfg: dict, logo_bytes: bytes = None) -> bytes:
    w, h = 1280, 720
    sample = Image.new("RGB", (w, h), (20, 24, 38))
    d = ImageDraw.Draw(sample)
    # Stylish gradient background
    for y in range(h):
        r = int(20 + (y / h) * 35)
        g = int(24 + (y / h) * 45)
        b = int(42 + (y / h) * 68)
        d.line([(0, y), (w, y)], fill=(r, g, b))

    title_font = load_font(54)
    sub_font = load_font(28)
    d.text((80, 280), "SAMPLE THUMBNAIL PREVIEW", font=title_font, fill=(240, 240, 245))
    d.text((82, 355), "Aapka Watermark kuch is tarah dikhega", font=sub_font, fill=(170, 185, 210))

    buf = io.BytesIO()
    sample.save(buf, format="JPEG", quality=90)
    return apply_watermark(buf.getvalue(), wm_cfg, logo_bytes)
