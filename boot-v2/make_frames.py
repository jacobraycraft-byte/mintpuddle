#!/usr/bin/env python3
"""Generate MintPuddle Plymouth boot splash frames and preview.gif from concept.jpeg.

Uses only Pillow and the Python standard library.
Outputs:
  - frames/progress-00.png .. frames/progress-35.png (960x540 RGB PNGs)
  - preview.gif (seamless 36-frame loop)
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

WIDTH = 960
HEIGHT = 540
NUM_FRAMES = 36
GIF_FRAME_MS = 40  # ~25 fps, matching Plymouth's half-refresh pacing

# Puddle ellipse geometry mapped from concept.jpeg (2816x1536 -> 990x540 -> center-crop 960x540)
PUDDLE_CX = 480.0
PUDDLE_CY = 274.0
PUDDLE_RX = 370.0
PUDDLE_RY = 200.0

# MP logo bounding box in 960x540 coordinates
MP_BOX = (330, 135, 630, 310)
MP_CX = 480.0
MP_CY = 222.0

RESAMPLE_LANCZOS = (
    Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
)
RESAMPLE_BILINEAR = (
    Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
)
QUANTIZE_MEDIANCUT = (
    Image.Quantize.MEDIANCUT if hasattr(Image, "Quantize") else Image.MEDIANCUT
)
DITHER_FLOYD = (
    Image.Dither.FLOYDSTEINBERG if hasattr(Image, "Dither") else Image.FLOYDSTEINBERG
)


def clamp_u8(value: float) -> int:
    if value <= 0.0:
        return 0
    if value >= 255.0:
        return 255
    return int(round(value))


def smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 == edge0:
        return 1.0 if x >= edge1 else 0.0
    t = (x - edge0) / (edge1 - edge0)
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)


def colorize_l(mask_l: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    """Tint a single-channel L image with an RGB color using fast C LUTs."""
    r_lut = [clamp_u8(i * rgb[0] / 255.0) for i in range(256)]
    g_lut = [clamp_u8(i * rgb[1] / 255.0) for i in range(256)]
    b_lut = [clamp_u8(i * rgb[2] / 255.0) for i in range(256)]
    return Image.merge(
        "RGB",
        (mask_l.point(r_lut), mask_l.point(g_lut), mask_l.point(b_lut)),
    )


def prepare_base(concept_path: Path) -> tuple[Image.Image, Image.Image]:
    """Load concept.jpeg, scale/crop to 960x540, and return (clean_base, border_mask)."""
    src = Image.open(concept_path).convert("RGB")
    src_w, src_h = src.size

    scaled_w = round(src_w * HEIGHT / src_h)
    resized = src.resize((scaled_w, HEIGHT), RESAMPLE_LANCZOS)
    crop_left = max(0, (scaled_w - WIDTH) // 2)
    base = resized.crop((crop_left, 0, crop_left + WIDTH, HEIGHT))

    # Crush slight JPEG compression gray in the dark background to pure #000000
    black_floor_lut = [
        0 if v <= 3 else (v if v >= 16 else clamp_u8((v - 3) * 16.0 / 13.0))
        for v in range(256)
    ]
    base = base.point(black_floor_lut * 3)

    # Smooth vignette at the outer 22px/16px frame edges so sprites vanish into #000000
    border_buf = bytearray(WIDTH * HEIGHT)
    for y in range(HEIGHT):
        vy = min(smoothstep(0.0, 16.0, float(y)), smoothstep(0.0, 16.0, float(HEIGHT - 1 - y)))
        row_off = y * WIDTH
        for x in range(WIDTH):
            vx = min(smoothstep(0.0, 22.0, float(x)), smoothstep(0.0, 22.0, float(WIDTH - 1 - x)))
            border_buf[row_off + x] = clamp_u8(255.0 * vx * vy)

    border_mask = Image.frombytes("L", (WIDTH, HEIGHT), bytes(border_buf))
    black_bg = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    base = Image.composite(base, black_bg, border_mask)
    return base, border_mask


def build_letter_clip() -> Image.Image:
    """Hand-traced, lightly feathered polygon around the M and P letters only."""
    # Points were traced on a 4x enlargement of the 960x540 region starting at (280, 100)
    ox, oy, cw, ch, scale = 280, 100, 400, 240, 4
    outline = [
        (290, 262), (315, 238), (350, 224), (390, 217), (420, 231), (447, 275),
        (500, 340), (532, 385), (587, 427), (607, 480), (637, 470), (657, 406),
        (692, 361), (742, 311), (791, 260), (831, 229), (890, 219), (935, 216),
        (990, 231), (1050, 225), (1090, 202), (1127, 217), (1150, 236),
        (1200, 258), (1264, 292), (1297, 352), (1325, 383), (1325, 442),
        (1312, 521), (1283, 553), (1247, 592), (1192, 638), (1120, 660),
        (1050, 646), (990, 654), (950, 658), (944, 690), (952, 770), (938, 802),
        (918, 846), (818, 846), (798, 802), (783, 725), (793, 660), (808, 622),
        (818, 580), (803, 558), (807, 476), (783, 478), (768, 512), (728, 565),
        (718, 598), (690, 629), (640, 652), (575, 667), (533, 632), (478, 550),
        (450, 510), (437, 505), (434, 600), (436, 700), (431, 792), (405, 827),
        (400, 846), (378, 846), (338, 830), (286, 812), (278, 760), (280, 600),
        (280, 350),
    ]
    # Interior of the P bowl (removes a stray caustic streak inside it)
    bowl = [
        (975, 385), (1105, 373), (1150, 398), (1150, 460), (1118, 490),
        (1040, 507), (995, 507), (968, 480), (963, 420),
    ]
    big = Image.new("L", (cw * scale, ch * scale), 0)
    draw = ImageDraw.Draw(big)
    draw.polygon(outline, fill=255)
    draw.polygon(bowl, fill=0)
    clip = Image.new("L", (WIDTH, HEIGHT), 0)
    clip.paste(big.resize((cw, ch), RESAMPLE_LANCZOS), (ox, oy))
    return clip.filter(ImageFilter.GaussianBlur(0.7))


def build_masks(base: Image.Image) -> dict[str, Image.Image]:
    """Build crisp-preservation, exclusion, and edge-glow masks from concept.jpeg."""
    # 1. Text protection masks covering "MintPuddle" and "A Linux Mint Based System"
    # Wordmark spans roughly x=[322, 640], y=[312, 365]; subtitle x=[357, 604], y=[376, 401].
    text_hard = Image.new("L", (WIDTH, HEIGHT), 0)
    draw_hard = ImageDraw.Draw(text_hard)
    draw_hard.rounded_rectangle((308, 306, 652, 372), radius=18, fill=255)
    draw_hard.rounded_rectangle((340, 366, 620, 408), radius=14, fill=255)
    text_hard = text_hard.filter(ImageFilter.GaussianBlur(3.0))

    text_soft = Image.new("L", (WIDTH, HEIGHT), 0)
    draw_soft = ImageDraw.Draw(text_soft)
    draw_soft.rounded_rectangle((298, 307, 662, 376), radius=22, fill=255)
    draw_soft.rounded_rectangle((330, 362, 630, 414), radius=18, fill=255)
    text_soft = text_soft.filter(ImageFilter.GaussianBlur(7.0))

    # Exclusion mask: 0 across all text + soft buffer, 255 outside
    text_excl = ImageChops.multiply(
        ImageChops.invert(text_soft),
        ImageChops.invert(text_hard),
    )

    # 2. MP logo silhouette, crisp interior core, and perimeter edge-glow band
    x0, y0, x1, y1 = MP_BOX
    mp_patch = base.crop(MP_BOX)
    _, g_chan, _ = mp_patch.split()
    g_smooth = g_chan.filter(ImageFilter.GaussianBlur(1.2))

    # Brushed-metal MP body + outline has green channel well above the dark caustics (~40..105)
    sil_lut = [clamp_u8(255.0 * smoothstep(120.0, 150.0, float(v))) for v in range(256)]
    mp_sil_patch = g_smooth.point(sil_lut)
    mp_sil_patch = mp_sil_patch.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))

    mp_sil = Image.new("L", (WIDTH, HEIGHT), 0)
    mp_sil.paste(mp_sil_patch, (x0, y0))
    # The puddle ring crosses the top corners of MP_BOX and passes the threshold too
    mp_sil = ImageChops.multiply(mp_sil, build_letter_clip())

    # Crisp interior of MP letters (inset slightly so outer perimeter glow remains free to flicker)
    mp_core = mp_sil.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.GaussianBlur(1.5))

    # Narrow liquid-electric edge band hugging the perimeter of MP
    mp_outer = mp_sil.filter(ImageFilter.MaxFilter(9))
    mp_inner = mp_sil.filter(ImageFilter.MinFilter(5))
    mp_edge_band = ImageChops.subtract(mp_outer, mp_inner).filter(ImageFilter.GaussianBlur(3.0))
    mp_edge_band = ImageChops.multiply(mp_edge_band, text_excl)

    # Protection mask for ripples & particles (0 over MP body & text, 255 elsewhere)
    mp_protect = ImageChops.invert(
        mp_sil.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(2.0))
    )
    allow_mask = ImageChops.multiply(text_excl, mp_protect)
    static_restore = ImageChops.lighter(text_hard, mp_core)

    return {
        "text_excl": text_excl,
        "mp_sil": mp_sil,
        "mp_edge_band": mp_edge_band,
        "allow_mask": allow_mask,
        "static_restore": static_restore,
    }


def precompute_ripple_fields(
    base: Image.Image, allow_mask: Image.Image
) -> tuple[list[tuple[int, float, float, float, float]], list[tuple[int, float, float, float]]]:
    """Precompute active half-resolution coordinates for puddle ripples and outer rim glow."""
    w2, h2 = WIDTH // 2, HEIGHT // 2
    cx2, cy2 = PUDDLE_CX / 2.0, PUDDLE_CY / 2.0
    rx2, ry2 = PUDDLE_RX / 2.0, PUDDLE_RY / 2.0

    allow_half = allow_mask.resize((w2, h2), RESAMPLE_BILINEAR).tobytes()
    _, g_half, _ = base.resize((w2, h2), RESAMPLE_BILINEAR).split()
    ring_energy = g_half.filter(ImageFilter.GaussianBlur(2.0)).tobytes()

    ripple_pixels: list[tuple[int, float, float, float, float]] = []
    rim_pixels: list[tuple[int, float, float, float]] = []

    for y in range(h2):
        dy = (y - cy2) / ry2
        row_off = y * w2
        for x in range(w2):
            idx = row_off + x
            allow = allow_half[idx] / 255.0
            if allow <= 0.01:
                continue

            dx = (x - cx2) / rx2
            r = math.hypot(dx, dy)
            if r > 1.24:
                continue

            theta = math.atan2(dy, dx)
            re_norm = min(1.0, ring_energy[idx] / 95.0)

            # Inner caustic water breathes subtly (0.28), main ring zone ripples strongly (1.0)
            inner_env = 0.28 + 0.72 * smoothstep(0.32, 0.56, r)
            outer_env = 1.0 - smoothstep(0.92, 1.18, r)
            rw = allow * inner_env * outer_env
            if rw > 0.015:
                re_factor = 0.22 + 0.78 * re_norm
                ripple_pixels.append((idx, r, theta, rw, re_factor))

            # Outer luminous rim band (where concept.jpeg has bright glowing arc + sparkles)
            rim_env = smoothstep(0.78, 0.94, r) * (1.0 - smoothstep(0.98, 1.14, r))
            rim_w = allow * rim_env * (0.35 + 0.65 * re_norm)
            if rim_w > 0.015:
                rim_pixels.append((idx, r, theta, rim_w))

    return ripple_pixels, rim_pixels


def precompute_mp_edge_pixels(
    mp_edge_band: Image.Image,
) -> list[tuple[int, float, float]]:
    """Precompute active pixels in the MP perimeter edge-glow band."""
    x0, y0, x1, y1 = MP_BOX
    pw = x1 - x0
    ph = y1 - y0
    band_bytes = mp_edge_band.crop(MP_BOX).tobytes()
    active: list[tuple[int, float, float]] = []

    for py in range(ph):
        gy = y0 + py
        dy = gy - MP_CY
        row_off = py * pw
        for px in range(pw):
            idx = row_off + px
            val = band_bytes[idx]
            if val <= 2:
                continue
            gx = x0 + px
            theta = math.atan2(dy, gx - MP_CX)
            active.append((idx, theta, val / 255.0))

    return active


def generate_particles(
    allow_mask: Image.Image,
) -> list[tuple[float, float, float, float, float, float, float, float, float, float, int, float, float, tuple[int, int, int]]]:
    """Create deterministic particles on closed periodic orbits, strictly outside text & MP."""
    rng = random.Random(202605)
    allow_bytes = allow_mask.tobytes()
    particles = []

    # Target ~165 fine luminous mist specks matching concept.jpeg's outer ring & mist
    attempts = 0
    while len(particles) < 165 and attempts < 4000:
        attempts += 1
        theta0 = rng.uniform(-math.pi, math.pi)
        bucket = rng.random()
        if bucket < 0.70:
            # Main outer luminous ring & mist halo
            r0 = rng.gauss(0.97, 0.075)
            r0 = max(0.78, min(1.16, r0))
        elif bucket < 0.92:
            # Mid puddle rings
            r0 = rng.uniform(0.54, 0.80)
        else:
            # Far ambient drifting motes
            r0 = rng.uniform(1.14, 1.28)

        x0 = PUDDLE_CX + r0 * PUDDLE_RX * math.cos(theta0)
        y0 = PUDDLE_CY + r0 * PUDDLE_RY * math.sin(theta0)

        # Tangential + gentle radial closed-loop drift amplitude
        tan_x = -math.sin(theta0)
        tan_y = math.cos(theta0) * (PUDDLE_RY / PUDDLE_RX)
        tangential_amp = rng.uniform(5.0, 15.0)
        radial_amp = rng.uniform(2.0, 5.5)

        ax = tangential_amp * tan_x + radial_amp * math.cos(theta0)
        ay = tangential_amp * tan_y + radial_amp * math.sin(theta0)
        bx = rng.uniform(1.0, 3.5)
        by = rng.uniform(1.0, 3.0)

        max_dx = abs(ax) + abs(bx) + 6.0
        max_dy = abs(ay) + abs(by) + 6.0

        # Ensure the entire closed orbit stays outside the text zone and MP logo
        safe = True
        for sx in (-1.0, 0.0, 1.0):
            for sy in (-1.0, 0.0, 1.0):
                cx = int(round(x0 + sx * max_dx))
                cy = int(round(y0 + sy * max_dy))
                if cx < 16 or cx >= WIDTH - 16 or cy < 12 or cy >= HEIGHT - 12:
                    safe = False
                    break
                if allow_bytes[cy * WIDTH + cx] < 235:
                    safe = False
                    break
            if not safe:
                break
        if not safe:
            continue

        px_off = rng.uniform(0.0, 2.0 * math.pi)
        py_off = px_off + rng.uniform(-0.35, 0.35)
        p2_off = rng.uniform(0.0, 2.0 * math.pi)
        pt_off = rng.uniform(0.0, 2.0 * math.pi)
        k_tw = rng.choice((1, 2))
        core_r = rng.uniform(0.75, 1.55)
        brightness = rng.uniform(0.45, 1.0)
        tint = (
            (175, 255, 228)
            if rng.random() < 0.45
            else (95, 238, 192)
        )

        particles.append(
            (x0, y0, ax, ay, bx, by, px_off, py_off, p2_off, pt_off, k_tw, core_r, brightness, tint)
        )

    return particles


def render_frame(
    frame_idx: int,
    base: Image.Image,
    border_mask: Image.Image,
    black_bg: Image.Image,
    static_restore: Image.Image,
    allow_rgb: Image.Image,
    ripple_pixels: list[tuple[int, float, float, float, float]],
    rim_pixels: list[tuple[int, float, float, float]],
    mp_edge_pixels: list[tuple[int, float, float]],
    particles: list,
) -> Image.Image:
    """Render one frame of the seamless 36-frame MintPuddle animation."""
    phase = 2.0 * math.pi * frame_idx / NUM_FRAMES
    w2, h2 = WIDTH // 2, HEIGHT // 2

    # 1. Moving outward elliptical ripples (computed at half-res for speed & silky smoothness)
    trough_buf = bytearray([255]) * (w2 * h2)
    crest_buf = bytearray(w2 * h2)

    for idx, r, theta, rw, re_factor in ripple_pixels:
        w1 = math.sin(24.0 * r - phase + 0.35 * math.sin(2.0 * theta - phase))
        w2_wave = math.sin(38.0 * r - 2.0 * phase - 0.25 * math.cos(3.0 * theta + phase))
        wave = 0.68 * w1 + 0.32 * w2_wave

        if wave < 0.0:
            trough_val = 255.0 * (1.0 - 0.24 * (-wave) * rw)
            trough_buf[idx] = clamp_u8(trough_val)
        else:
            crest_val = 125.0 * (wave ** 1.75) * rw * re_factor
            crest_buf[idx] = clamp_u8(crest_val)

    trough_l = Image.frombytes("L", (w2, h2), bytes(trough_buf)).resize(
        (WIDTH, HEIGHT), RESAMPLE_BILINEAR
    )
    crest_l = Image.frombytes("L", (w2, h2), bytes(crest_buf)).resize(
        (WIDTH, HEIGHT), RESAMPLE_BILINEAR
    )

    frame = ImageChops.multiply(base, trough_l.convert("RGB"))
    frame = ImageChops.add(frame, colorize_l(crest_l, (88, 242, 194)))

    # 2. Shimmering outer puddle rim glow
    rim_buf = bytearray(w2 * h2)
    for idx, r, theta, rim_w in rim_pixels:
        flick = (
            0.48
            + 0.30 * math.sin(2.0 * theta - phase)
            + 0.22 * math.cos(5.0 * theta + 2.0 * phase)
        )
        if flick > 0.0:
            rim_buf[idx] = clamp_u8(68.0 * flick * rim_w)

    rim_l = Image.frombytes("L", (w2, h2), bytes(rim_buf)).resize(
        (WIDTH, HEIGHT), RESAMPLE_BILINEAR
    )
    frame = ImageChops.add(frame, colorize_l(rim_l, (55, 220, 172)))

    # 3. Flickering electric-liquid edge glow around the MP emblem
    x0, y0, x1, y1 = MP_BOX
    pw, ph = x1 - x0, y1 - y0
    mp_buf = bytearray(pw * ph)
    for idx, theta, weight in mp_edge_pixels:
        edge_flick = (
            0.45
            + 0.28 * math.sin(3.0 * theta + phase)
            + 0.18 * math.sin(7.0 * theta - 2.0 * phase)
            + 0.14 * math.cos(11.0 * theta + 3.0 * phase)
        )
        if edge_flick > 0.0:
            mp_buf[idx] = clamp_u8(95.0 * min(1.0, edge_flick) * weight)

    mp_patch_l = Image.frombytes("L", (pw, ph), bytes(mp_buf))
    mp_glow_l = Image.new("L", (WIDTH, HEIGHT), 0)
    mp_glow_l.paste(mp_patch_l, (x0, y0))
    frame = ImageChops.add(frame, colorize_l(mp_glow_l, (168, 255, 228)))

    # 4. Drifting luminous mist particles (closed periodic loops, masked away from text & MP)
    p_layer = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    p_draw = ImageDraw.Draw(p_layer, "RGBA")
    for (
        px0,
        py0,
        ax,
        ay,
        bx,
        by,
        px_off,
        py_off,
        p2_off,
        pt_off,
        k_tw,
        core_r,
        brightness,
        tint,
    ) in particles:
        px = px0 + ax * math.cos(phase + px_off) + bx * math.sin(2.0 * phase + p2_off)
        py = py0 + ay * math.sin(phase + py_off) + by * math.cos(2.0 * phase + p2_off)
        twinkle = 0.28 + 0.72 * (0.5 + 0.5 * math.sin(k_tw * phase + pt_off))
        strength = brightness * twinkle

        halo_r = core_r * 2.5
        halo_a = clamp_u8(90.0 * strength)
        core_a = clamp_u8(235.0 * strength)

        p_draw.ellipse(
            (px - halo_r, py - halo_r, px + halo_r, py + halo_r),
            fill=(tint[0], tint[1], tint[2], halo_a),
        )
        p_draw.ellipse(
            (px - core_r, py - core_r, px + core_r, py + core_r),
            fill=(228, 255, 244, core_a),
        )

    p_layer = p_layer.filter(ImageFilter.GaussianBlur(0.6))
    p_layer = ImageChops.multiply(p_layer, allow_rgb)
    frame = ImageChops.add(frame, p_layer)

    # 5. Keep MP core and MintPuddle + subtitle text crisp, still, and completely untouched
    frame = Image.composite(base, frame, static_restore)

    # 6. Guarantee pure #000000 edges for seamless Plymouth centering
    frame = Image.composite(frame, black_bg, border_mask)
    return frame


def main() -> None:
    root = Path(__file__).resolve().parent
    concept_path = root / "concept.jpeg"
    frames_dir = root / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    base, border_mask = prepare_base(concept_path)
    masks = build_masks(base)
    ripple_pixels, rim_pixels = precompute_ripple_fields(base, masks["allow_mask"])
    mp_edge_pixels = precompute_mp_edge_pixels(masks["mp_edge_band"])
    particles = generate_particles(masks["allow_mask"])

    black_bg = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    allow_rgb = masks["allow_mask"].convert("RGB")
    static_restore = masks["static_restore"]

    rendered_frames: list[Image.Image] = []
    for f in range(NUM_FRAMES):
        frame = render_frame(
            frame_idx=f,
            base=base,
            border_mask=border_mask,
            black_bg=black_bg,
            static_restore=static_restore,
            allow_rgb=allow_rgb,
            ripple_pixels=ripple_pixels,
            rim_pixels=rim_pixels,
            mp_edge_pixels=mp_edge_pixels,
            particles=particles,
        )
        out_path = frames_dir / f"progress-{f:02d}.png"
        frame.save(out_path, format="PNG")
        rendered_frames.append(frame)

    gif_frames = [
        img.quantize(colors=256, method=QUANTIZE_MEDIANCUT, dither=DITHER_FLOYD)
        for img in rendered_frames
    ]
    gif_frames[0].save(
        root / "preview.gif",
        save_all=True,
        append_images=gif_frames[1:],
        duration=GIF_FRAME_MS,
        loop=0,
        optimize=False,
    )


if __name__ == "__main__":
    main()
