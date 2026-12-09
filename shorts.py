"""블로그 사진·영상으로 세로 숏츠(1080x1920) 만들기.

  python shorts.py <shorts.json>

shorts.json (글 폴더 drafts/<글>/ 안에 둠):
{
  "draft": "draft.json",                 # 같은 폴더의 draft.json (사진 위치·모자이크 정보)
  "title": "부산 크리스마스 마켓\\n크리스마스 빌리지",   # 화면 위쪽 고정 제목 (이모지 X)
  "scenes": [
    {"file": "20261204_163130.jpg", "caption": "영화의전당에서 하는\\n크리스마스 빌리지!", "dur": 2.2},
    {"file": "20261204_173455.mp4", "caption": "해 지면 회전목마 반짝", "start": 0, "dur": 3}
  ],
  "ending": "자세한 후기는\\n블로그 '깨알미소'에서!"
}
→ 같은 폴더에 shorts.mp4 (H.264, 30fps, 무음 오디오 트랙 — 음악은 앱에서 넣기)

- 사진 얼굴은 draft.json 의 mosaic 그대로(없으면 자동 검출), 영상은 프레임마다 자동 검출해서 모자이크
- 원본 사진·영상은 건드리지 않음
- 사진이 '다 쓴 사진'으로 옮겨졌어도 자동으로 찾아감
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import mosaic

W, H, FPS = 1080, 1920, 30
FADE = 0.3                     # 장면 전환 페이드(초)
PHOTO_TOP, PHOTO_H = 300, 1440  # 가운데 사진 영역 (3:4 사진이 꽉 차는 크기)
FONT = "C:/Windows/Fonts/malgunbd.ttf"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT, size)


def _find(name: str, media_dir: Path) -> Path:
    """원래 폴더 → '다 쓴 사진/<날짜>/<폴더명>' 순서로 찾기."""
    p = Path(name)
    if p.is_absolute() and p.exists():
        return p
    p = media_dir / name
    if p.exists():
        return p
    used = media_dir.parent / "다 쓴 사진"
    for c in sorted(used.glob(f"*/{media_dir.name}/{name}"), reverse=True):
        return c
    raise FileNotFoundError(f"사진/영상을 못 찾음: {name}")


def _text(draw: ImageDraw.ImageDraw, xy_center: tuple[int, int], text: str, size: int,
          fill=(255, 255, 255), stroke=(0, 0, 0)) -> None:
    f = _font(size)
    lines = text.split("\n")
    lh = int(size * 1.3)
    y = xy_center[1] - lh * len(lines) // 2
    for line in lines:
        w = draw.textlength(line, font=f)
        draw.text((xy_center[0] - w / 2, y), line, font=f, fill=fill,
                  stroke_width=max(3, size // 12), stroke_fill=stroke)
        y += lh


def _overlay(title: str, caption: str) -> Image.Image:
    """제목·자막 투명 레이어."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    if title:
        _text(d, (W // 2, 190), title, 64)
    if caption:
        _text(d, (W // 2, PHOTO_TOP + PHOTO_H - 230), caption, 70, stroke=(40, 20, 20))
    return ov


def _background(img: Image.Image) -> Image.Image:
    """화면 꽉 채운 흐린 배경."""
    s = max(W / img.width, H / img.height)
    bg = img.resize((int(img.width * s) + 1, int(img.height * s) + 1))
    l, t = (bg.width - W) // 2, (bg.height - H) // 2
    bg = bg.crop((l, t, l + W, t + H)).filter(ImageFilter.GaussianBlur(40))
    return Image.blend(bg, Image.new("RGB", (W, H)), 0.45)


def _compose(fg: np.ndarray, bg: Image.Image, ov: Image.Image, zoom: float) -> np.ndarray:
    """흐린 배경 + 가운데 사진(zoom 배) + 글씨 → RGB 배열."""
    fh, fw = fg.shape[:2]
    s = min(W / fw, PHOTO_H / fh)
    tw, th = int(fw * s), int(fh * s)
    # 줌: 가운데를 잘라서 같은 크기로
    cw, ch = int(fw / zoom), int(fh / zoom)
    x0, y0 = (fw - cw) // 2, (fh - ch) // 2
    part = cv2.resize(fg[y0:y0 + ch, x0:x0 + cw], (tw, th), interpolation=cv2.INTER_AREA)
    canvas = bg.copy()
    canvas.paste(Image.fromarray(part), ((W - tw) // 2, PHOTO_TOP + (PHOTO_H - th) // 2))
    canvas.paste(ov, (0, 0), ov)
    return np.asarray(canvas)


def _photo_frames(path: Path, boxes, dur: float, ov: Image.Image):
    img = mosaic._load(path)
    if boxes is None:
        bx = mosaic.detect(img)
    else:
        bx = [(int(x * img.width), int(y * img.height), int(w * img.width), int(h * img.height))
              for x, y, w, h, *_ in boxes]
    for b in bx:
        mosaic._pixelate(img, b)
    img.thumbnail((1600, 1600))
    bg, fg = _background(img), np.asarray(img)
    n = int(dur * FPS)
    for i in range(n):
        yield _compose(fg, bg, ov, 1.0 + 0.08 * i / max(1, n - 1))  # 천천히 확대


def _video_frames(path: Path, start: float, dur: float, ov: Image.Image):
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    n, t, bg = int(dur * FPS), 0.0, None
    frame = None
    for i in range(n):
        want = start + i / FPS
        while t <= want:  # 원본 fps 와 상관없이 30fps 로 맞춤
            ok, f = cap.read()
            if not ok:
                break
            frame, t = f, t + 1 / src_fps
        if frame is None:
            break
        img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        for b in mosaic.detect(img):
            mosaic._pixelate(img, b)
        img.thumbnail((1600, 1600))
        if bg is None:
            bg = _background(img)
        yield _compose(np.asarray(img), bg, ov, 1.0)
    cap.release()


def _ending_frames(text: str, last: np.ndarray, dur: float = 2.0):
    bg = Image.fromarray(last).filter(ImageFilter.GaussianBlur(30))
    bg = Image.blend(bg, Image.new("RGB", (W, H)), 0.5)
    d = ImageDraw.Draw(bg)
    _text(d, (W // 2, H // 2), text, 80)
    arr = np.asarray(bg)
    for _ in range(int(dur * FPS)):
        yield arr


def build(spec_path: Path) -> Path:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    d = json.loads((spec_path.parent / spec.get("draft", "draft.json")).read_text(encoding="utf-8"))
    media_dir = Path(d["media_dir"])
    marks = {Path(k).name: v for k, v in (d.get("mosaic") or {}).items()}
    out = spec_path.parent / spec.get("out", "shorts.mp4")

    import imageio_ffmpeg
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    prev, total = None, 0
    title = spec.get("title", "")
    for k, sc in enumerate(spec["scenes"], 1):
        path = _find(sc["file"], media_dir)
        ov = _overlay(title, sc.get("caption", ""))
        dur = float(sc.get("dur", 2.2))
        if path.suffix.lower() in {".mp4", ".mov", ".m4v", ".avi"}:
            frames = _video_frames(path, float(sc.get("start", 0)), dur, ov)
        else:
            frames = _photo_frames(path, marks.get(path.name), dur, ov)
        print(f"  장면 {k}/{len(spec['scenes'])}: {path.name}", flush=True)
        fade = int(FADE * FPS)
        for i, f in enumerate(frames):
            if prev is not None and i < fade:  # 이전 장면 마지막 프레임에서 부드럽게 전환
                a = (i + 1) / (fade + 1)
                f = (prev.astype(np.float32) * (1 - a) + f.astype(np.float32) * a).astype(np.uint8)
            proc.stdin.write(np.ascontiguousarray(f).tobytes())
            last = f
            total += 1
        prev = last
    if spec.get("ending") and prev is not None:
        for f in _ending_frames(spec["ending"], prev):
            proc.stdin.write(f.tobytes())
            total += 1
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg 인코딩 실패")
    print(f"✔ 숏츠 완성: {out} ({total / FPS:.1f}초)")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    build(Path(sys.argv[1]))
