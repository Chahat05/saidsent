"""Render docs/demo.gif from a real run of `saidsent demo --brief` (no screen recorder needed).

    python docs/make_gif.py

The text in the GIF is the program's actual output, captured at render time.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
SIZE, PAD, COLS = 15, 18, 96
BG, FG, DIM = (22, 24, 29), (220, 223, 228), (128, 134, 145)
RED, YEL, GRN, BLUE = (240, 98, 98), (230, 192, 92), (120, 200, 120), (110, 170, 240)


def capture(cmd: str) -> list[str]:
    out = subprocess.run([sys.executable, "-m", "saidsent", *cmd.split()[1:], "--no-color"], cwd=ROOT / "src",
                         capture_output=True, text=True).stdout.rstrip("\n").splitlines()
    lines = []
    for ln in out:
        indent = len(ln) - len(ln.lstrip())
        wrapped = textwrap.wrap(ln, COLS, subsequent_indent=" " * (indent + 9 if ln.startswith(("actually", "said")) else indent + 5)) or [""]
        lines += wrapped
    return lines


def color_of(line: str):
    s = line.lstrip()
    if line.startswith(" " * 9):  # wrapped continuation of the said/actually lines
        return FG
    if line.startswith("FAIL"):
        return RED
    if line.startswith("PASS"):
        return GRN
    if s.startswith("x "):
        return RED
    if s.startswith("! "):
        return YEL
    if s.startswith("- ") or s.startswith("exit") or line.startswith("     "):
        return DIM
    return FG


def render(prompt_lines: list[tuple[str, list[str]]]) -> list[tuple[Image.Image, int]]:
    font, bold = ImageFont.truetype(FONT, SIZE), ImageFont.truetype(BOLD, SIZE)
    cw = font.getbbox("M")[2]
    lh = SIZE + 6
    max_lines = max(len(out) + 2 for _, out in prompt_lines) + 2
    W, H = PAD * 2 + cw * (COLS + 4), PAD * 2 + lh * max_lines + 26
    frames = []

    def frame(screen: list[tuple[str, tuple]], cursor: bool = False):
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            d.ellipse([PAD + i * 20, 9, PAD + i * 20 + 11, 20], fill=c)
        d.text((W // 2 - 40, 6), "saidsent", font=font, fill=DIM)
        y = 26 + PAD
        for text, col in screen:
            if text.startswith("$ "):
                d.text((PAD, y), "$", font=bold, fill=BLUE)
                d.text((PAD + 2 * cw, y), text[2:], font=bold, fill=FG)
            elif text.startswith(("said ", "actually", "receipts")):
                label, rest = text[:9], text[9:]
                d.text((PAD, y), label, font=font, fill=DIM)
                d.text((PAD + 9 * cw, y), rest, font=font, fill=FG)
            else:
                d.text((PAD, y), text, font=bold if text.startswith(("FAIL", "PASS")) else font, fill=col)
            y += lh
        if cursor:
            last = screen[-1][0] if screen else "$ "
            d.rectangle([PAD + len(last) * cw, y - lh + 2, PAD + len(last) * cw + cw - 2, y - 4], fill=FG)
        return im

    for cmd, out in prompt_lines:
        screen: list[tuple[str, tuple]] = []
        for i in range(2, len(cmd) + 1):
            frames.append((frame(screen + [(cmd[:i], FG)], cursor=True), 45))
        frames.append((frame(screen + [(cmd, FG)], cursor=True), 500))
        screen.append((cmd, FG))
        for ln in out:
            screen.append((ln, color_of(ln)))
            frames.append((frame(screen), 140 if ln.strip() else 60))
        frames.append((frame(screen), 4500))
    return frames


def main():
    scenes = [("$ saidsent demo --brief", capture("saidsent demo --brief"))]
    frames = render(scenes)
    out = ROOT / "docs" / "demo.gif"
    imgs = [f.convert("P", palette=Image.ADAPTIVE, colors=32) for f, _ in frames]
    imgs[0].save(out, save_all=True, append_images=imgs[1:], duration=[d for _, d in frames], loop=0, optimize=True)
    frames[-1][0].save(ROOT / "docs" / "demo-final.png")
    print(out, len(frames), "frames", out.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
