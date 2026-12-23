"""Draws a test room: a photo with objects placed, moved and taken away by a hand.
usage: make_scene.py <background photo> <out folder>      writes scene.mp4 and stills"""
import sys
import cv2, numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
bg = Image.open(sys.argv[1]).convert("RGB"); out = sys.argv[2]
w, h = 1280, 720
k = max(w / bg.width, h / bg.height); bg = bg.resize((round(bg.width * k), round(bg.height * k)))
bg = bg.crop(((bg.width - w) // 2, bg.height - h, (bg.width - w) // 2 + w, bg.height))
font = ImageFont.truetype("/System/Library/Fonts/Apple Color Emoji.ttc", 160)
def thing(img, ch, xy, size, angle=0):
    e = Image.new("RGBA", (200, 200)); ImageDraw.Draw(e).text((20, 20), ch, font=font, embedded_color=True)
    e = e.rotate(angle).resize((size, size), Image.LANCZOS)
    shadow = Image.new("RGBA", e.size, (0, 0, 0, 0)); shadow.putalpha(e.split()[3].point(lambda a: a // 3))
    img.paste(shadow.filter(ImageFilter.GaussianBlur(3)), (xy[0] + 4, xy[1] + 5), shadow.filter(ImageFilter.GaussianBlur(3)))
    img.paste(e, xy, e)
KEYS, GLASSES, PHONE = "\U0001F511", "\U0001F453", "\U0001F4F1"
A, B, C, D = (560, 560), (820, 590), (300, 600), (980, 520)
# (things on show, seconds)
steps = [([], 5), ([(KEYS, A)], 6), ([(KEYS, A), (GLASSES, B)], 6), ([(KEYS, A), (GLASSES, B), (PHONE, C)], 6), ([(GLASSES, B), (PHONE, C)], 6)]
fps, rng = 10, np.random.default_rng(1)
vid = cv2.VideoWriter(f"{out}/scene.mp4", cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
def frame(things, hand=None):
    img = bg.copy()
    for ch, xy in things: thing(img, ch, xy, 74, 25)
    if hand is not None:
        d = ImageDraw.Draw(img); d.line([(w, h + 60), hand], fill=(196, 146, 118), width=90); d.ellipse([hand[0] - 60, hand[1] - 50, hand[0] + 60, hand[1] + 50], fill=(205, 155, 127))
    a = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR).astype(np.int16) + rng.integers(-4, 5, (h, w, 1))
    return np.clip(a, 0, 255).astype(np.uint8)
for i, (things, sec) in enumerate(steps):
    still = frame(things); cv2.imwrite(f"{out}/still{i}.jpg", still)
    for _ in range(sec * fps): vid.write(frame(things))
    if i + 1 < len(steps):
        new = steps[i + 1][0]; spot = next(iter(set(new) ^ set(things)))[1]
        for s in list(np.linspace(0, 1, 8)) + list(np.linspace(1, 0, 8)):
            vid.write(frame(things if len(vid_done := []) or s < 1 else new, (int(w + (spot[0] - w) * s), int(h + (spot[1] - h) * s))))
vid.release()
