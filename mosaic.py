"""사진 속 사람 얼굴 자동 모자이크 (원본은 건드리지 않고 새 파일로 저장).

  python mosaic.py <사진 폴더 또는 파일...> [--out 미리보기폴더]
    → 얼굴 찾은 위치를 빨간 네모로 표시한 미리보기 저장 (검수용)

얼굴 검출: OpenCV YuNet (models/face_detection_yunet_2023mar.onnx)
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

MODEL = Path(__file__).parent / "models" / "face_detection_yunet_2023mar.onnx"
SCORE = 0.6       # 얼굴 판정 기준 (낮을수록 많이 잡음)
PAD = 0.35        # 얼굴 네모를 이만큼 넓혀서 모자이크 (머리카락·턱 포함)
_det = None


def _detector():
    global _det
    if _det is None:
        _det = cv2.FaceDetectorYN.create(str(MODEL), "", (320, 320), SCORE, 0.3, 5000)
    return _det


def _load(path: Path) -> Image.Image:
    return ImageOps.exif_transpose(Image.open(path)).convert("RGB")


def detect(img: Image.Image) -> list[tuple[int, int, int, int]]:
    """얼굴 네모 목록 (x, y, w, h)."""
    return [b[:4] for b in detect_scored(img)]


def detect_scored(img: Image.Image) -> list[tuple[int, int, int, int, float]]:
    """얼굴 네모 + 점수. 작은 얼굴도 잡도록 원본 크기(최대 2000px)로 검출."""
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    h, w = arr.shape[:2]
    scale = min(1.0, 2000 / max(h, w))
    if scale < 1:
        arr = cv2.resize(arr, (int(w * scale), int(h * scale)))
    det = _detector()
    det.setInputSize((arr.shape[1], arr.shape[0]))
    _, faces = det.detect(arr)
    boxes = []
    for f in faces if faces is not None else []:
        x, y, fw, fh = (f[:4] / scale).tolist()
        boxes.append((int(x), int(y), int(fw), int(fh), round(float(f[14]), 2)))
    return boxes


def _pixelate(img: Image.Image, box: tuple[int, int, int, int]) -> None:
    x, y, w, h = box
    px, py = int(w * PAD), int(h * PAD)
    l, t = max(0, x - px), max(0, y - py)
    r, b = min(img.width, x + w + px), min(img.height, y + h + py)
    if r - l < 2 or b - t < 2:
        return
    region = img.crop((l, t, r, b))
    block = max(6, (r - l) // 8)  # 얼굴 너비를 8칸 정도로
    small = region.resize((max(1, (r - l) // block), max(1, (b - t) // block)), Image.BILINEAR)
    img.paste(small.resize(region.size, Image.NEAREST), (l, t))


def mosaic_file(src: Path, dst: Path, extra: list | None = None) -> int:
    """얼굴 모자이크한 사본 저장. 모자이크 개수 반환 (0 이면 저장 안 함).
    extra=None: 자동 검출 전부 / extra=[[x,y,w,h], ...] (0~1 비율): 그 영역만."""
    img = _load(src)
    if extra is None:  # 검수 안 한 사진: 자동 검출 전부
        boxes = detect(img)
    else:              # 검수한 사진: 지정한 영역만 ([] 면 모자이크 없음)
        boxes = [(int(x * img.width), int(y * img.height), int(w * img.width), int(h * img.height))
                 for x, y, w, h, *_ in extra]
    if not boxes:
        return 0
    for box in boxes:
        _pixelate(img, box)
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst, quality=92)
    return len(boxes)


def preview(src: Path, out_dir: Path) -> list[list[float]]:
    """검수용: 검출된 얼굴에 번호 붙은 빨간 네모를 그린 사진 저장. 반환: [[x,y,w,h,점수]] (0~1 비율)."""
    from PIL import ImageDraw, ImageFont

    img = _load(src) if src.suffix.lower() != ".gif" else Image.open(src).convert("RGB")  # GIF 는 첫 장면
    boxes = detect_scored(img)
    marked = img.copy()
    d = ImageDraw.Draw(marked)
    lw = max(4, img.width // 200)
    try:
        font = ImageFont.truetype("arial.ttf", max(24, img.width // 30))
    except OSError:
        font = None
    for i, (x, y, w, h, s) in enumerate(boxes, 1):
        d.rectangle((x, y, x + w, y + h), outline="red", width=lw)
        d.text((x, max(0, y - lw * 10)), f"{i}", fill="yellow", font=font, stroke_width=3, stroke_fill="black")
    out_dir.mkdir(parents=True, exist_ok=True)
    marked.thumbnail((1200, 1200))
    marked.save(out_dir / f"{src.stem}.jpg", quality=80)
    W, H = img.size
    return [[round(x / W, 4), round(y / H, 4), round(w / W, 4), round(h / H, 4), s] for x, y, w, h, s in boxes]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    out = Path("logs") / "mosaic-preview"
    if "--out" in args:
        i = args.index("--out")
        out = Path(args[i + 1])
        del args[i:i + 2]
    files = []
    for a in map(Path, args):
        files += sorted(p for p in a.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".heic", ".webp")) if a.is_dir() else [a]
    import json

    found = {}
    for f in files:
        boxes = preview(f, out)
        print(f"{f.name}: 얼굴 후보 {len(boxes)}개 {[b[4] for b in boxes]}")
        found[f.name] = boxes
    (out / "faces.json").write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"미리보기: {out.resolve()}  (번호별 좌표: faces.json)")
    print("→ 진짜 얼굴 번호만 골라 draft.json 의 \"mosaic\": {파일명: [[x,y,w,h], ...]} 에 넣기. [] = 모자이크 안 함")
