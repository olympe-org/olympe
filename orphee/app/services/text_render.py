import os
import re

from PIL import Image, ImageDraw, ImageFont

from ..config import MONTAGE_FONTS_DIR

EMOJI_FONT_PATH = os.path.join(MONTAGE_FONTS_DIR, "Apple-Color-Emoji.ttc")

# Apple Color Emoji est une police bitmap — tailles disponibles uniquement
_EMOJI_SIZES = [20, 32, 40, 48, 64, 96, 160]

def _nearest_emoji_size(size: int) -> int:
    return min(_EMOJI_SIZES, key=lambda s: abs(s - size))

# Matches common emoji Unicode ranges (including ZWJ sequences)
_EMOJI_RE = re.compile(
    r"["
    r"\U0001F000-\U0001FFFF"
    r"\U00002600-\U000027BF"
    r"\U0001F900-\U0001FAFF"
    r"\uFE00-\uFE0F"
    r"\u200D"
    r"\u20E3"
    r"\u2300-\u23FF"
    r"\u2B00-\u2BFF"
    r"]+",
    re.UNICODE,
)


def _parse_color(color: str) -> tuple[int, int, int, int]:
    """Converts '0xRRGGBB' or 'white'/'black' fallbacks to RGBA tuple."""
    raw = (color or "0xFFFFFF").strip()
    if raw.lower() == "white":
        return (255, 255, 255, 255)
    if raw.lower() == "black":
        return (0, 0, 0, 255)
    if raw.lower().startswith("0x") and len(raw) == 8:
        r = int(raw[2:4], 16)
        g = int(raw[4:6], 16)
        b = int(raw[6:8], 16)
        return (r, g, b, 255)
    return (255, 255, 255, 255)


def _split_runs(text: str) -> list[tuple[str, bool]]:
    """Splits text into (substring, is_emoji) runs."""
    runs: list[tuple[str, bool]] = []
    pos = 0
    for m in _EMOJI_RE.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], False))
        runs.append((m.group(), True))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], False))
    return runs or [("", False)]


_EMOJI_AVAIL: bool = os.path.exists(EMOJI_FONT_PATH)
_FONT_CACHE: dict[tuple, ImageFont.FreeTypeFont] = {}

def _load_font(path: str, size: int, index: int = 0) -> ImageFont.FreeTypeFont:
    key = (path, size, index)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(path, size, index=index)
    return _FONT_CACHE[key]


def _font_line_h(font: ImageFont.FreeTypeFont, border_w: int) -> int:
    """Font-metric line height (ascent+descent+stroke), fixed per font regardless of glyph content."""
    ascent, descent = font.getmetrics()
    return ascent + descent + 2 * border_w


def _fonts_for(font_path: str, size: int) -> tuple[ImageFont.FreeTypeFont, ImageFont.FreeTypeFont]:
    text_font = _load_font(font_path, size)
    emoji_font = _load_font(EMOJI_FONT_PATH, _nearest_emoji_size(size), index=0) if _EMOJI_AVAIL else text_font
    return text_font, emoji_font


def _measure_runs(text: str, text_font, emoji_font, border_w: int) -> list[tuple[str, bool, int, int, int]]:
    """(texte, emoji?, largeur, hauteur, décalage haut) par segment."""
    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    measured = []
    for run_text, is_emoji_run in _split_runs(text):
        font = emoji_font if is_emoji_run else text_font
        sw   = 0 if is_emoji_run else border_w
        bbox = tmp_draw.textbbox((0, 0), run_text, font=font, stroke_width=sw)
        measured.append((run_text, is_emoji_run, max(bbox[2] - bbox[0], 1), max(bbox[3] - bbox[1], 1), bbox[1]))
    return measured


def _line_width(text: str, font_path: str, size: int, border_w: int) -> int:
    text_font, emoji_font = _fonts_for(font_path, size)
    return sum(m[2] for m in _measure_runs(text, text_font, emoji_font, border_w)) + 2


def wrap_lines(text: str, font_path: str, size: int, border_w: int, max_width: int) -> list[str]:
    """Retour à la ligne glouton par mots ; un mot plus large que la ligne
    reste entier (jamais coupé au milieu)."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for word in paragraph.split(" "):
            candidate = f"{current} {word}" if current else word
            if current and _line_width(candidate, font_path, size, border_w) > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        lines.append(current)
    return lines


def _render_line(text: str, font_path: str, size: int, color: str, border_w: int, border_color: str) -> Image.Image:
    """Une ligne texte+emojis sur fond transparent (hauteur = hauteur de
    ligne de la police + 4 px, pour un centrage vertical constant)."""
    fill        = _parse_color(color)
    stroke_fill = _parse_color(border_color)
    text_font, emoji_font = _fonts_for(font_path, size)
    metrics = _measure_runs(text, text_font, emoji_font, border_w)

    total_w = sum(m[2] for m in metrics)
    total_h = max(m[3] for m in metrics) if metrics else size
    line_h   = _font_line_h(text_font, border_w)
    canvas_h = max(line_h, total_h) + 4   # 2 px de marge en haut et en bas
    top_off  = (canvas_h - total_h) // 2  # toujours >= 2

    img  = Image.new("RGBA", (total_w + 2, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x = 0
    for run_text, is_emoji_run, rw, _rh, rtop in metrics:
        y = -rtop + top_off
        if is_emoji_run:
            draw.text((x, y), run_text, font=emoji_font, embedded_color=True)
        else:
            draw.text((x, y), run_text, font=text_font, fill=fill, stroke_width=border_w, stroke_fill=stroke_fill)
        x += rw
    return img


def render_text_png(
    text: str,
    font_path: str,
    size: int,
    color: str,
    border_w: int,
    output_path: str,
    border_color: str = "0x000000",
    max_width: int | None = None,
    align: str = "center",
) -> tuple[int, int]:
    """Texte (avec emojis) sur PNG transparent, sur plusieurs lignes si
    `max_width` est dépassée, alignées selon `align`. Retourne (largeur, hauteur)."""
    lines = wrap_lines(text, font_path, size, border_w, max_width) if max_width else [text]
    images = [_render_line(line, font_path, size, color, border_w, border_color) for line in lines]
    width = max(i.width for i in images)
    height = sum(i.height for i in images)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    y = 0
    for image in images:
        if align == "left":
            x = 0
        elif align == "right":
            x = width - image.width
        else:
            x = (width - image.width) // 2
        canvas.paste(image, (x, y))
        y += image.height
    canvas.save(output_path, "PNG")
    return (width, height)
