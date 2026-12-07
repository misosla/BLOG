"""자동 글쓰기 전 사진 준비: 번호 붙은 모아보기 / 얼굴 후보 미리보기 / 가운데(서명) 확인용 잘라보기.

결과는 <사진폴더>/../_work/ 에 저장 → 클로드코드가 Read 로 보고 판단.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

import mosaic
from draft import PHOTO_EXTS

TILE_W, TILE_H = 450, 600


def _font(size: int):
    try:
        return ImageFont.truetype("arial.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _open(p: Path) -> Image.Image:
    im = Image.open(p)
    if p.suffix.lower() == ".gif":
        return im.convert("RGB")  # 첫 장면
    return ImageOps.exif_transpose(im).convert("RGB")


def contact_sheets(files: list[Path], out: Path, per: int = 9) -> list[Path]:
    """3x3 번호 모아보기 (번호 = files 순서 1부터)."""
    sheets = []
    for s in range(0, len(files), per):
        sheet = Image.new("RGB", (TILE_W * 3, TILE_H * 3), "white")
        for k, f in enumerate(files[s:s + per]):
            im = _open(f)
            im.thumbnail((TILE_W - 6, TILE_H - 6))
            x, y = (k % 3) * TILE_W, (k // 3) * TILE_H
            sheet.paste(im, (x + 3, y + 3))
            ImageDraw.Draw(sheet).text((x + 10, y + 10), str(s + k + 1), fill="red", font=_font(40),
                                       stroke_width=3, stroke_fill="white")
        p = out / f"sheet{s // per + 1}.jpg"
        sheet.save(p, quality=85)
        sheets.append(p)
    return sheets


def center_sheet(files: list[Path], out: Path) -> Path:
    """각 사진 가운데 부분 모아보기 → 이미 서명(@hamimulso)이 있는지 확인용."""
    W, H = 400, 200
    sheet = Image.new("RGB", (W * 4, H * ((len(files) + 3) // 4)), "white")
    for i, f in enumerate(files):
        im = _open(f)
        w, h = im.size
        c = im.crop((int(w * .3), int(h * .4), int(w * .7), int(h * .6))).resize((W, H))
        ImageDraw.Draw(c).text((5, 5), str(i + 1), fill="yellow", font=_font(24), stroke_width=2, stroke_fill="black")
        sheet.paste(c, ((i % 4) * W, (i // 4) * H))
    p = out / "centers.jpg"
    sheet.save(p, quality=85)
    return p


def prepare(photo_dir: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in photo_dir.iterdir() if p.suffix.lower() in PHOTO_EXTS)
    index = {i + 1: f.name for i, f in enumerate(files)}
    sheets = contact_sheets(files, out) if files else []
    centers = center_sheet(files, out) if files else None
    faces = {}
    for f in files:
        boxes = mosaic.preview(f, out / "faces")
        if boxes:
            faces[f.name] = boxes
    info = {
        "photos": index,                       # 모아보기 번호 → 파일명
        "sheets": [str(p) for p in sheets],
        "centers": str(centers) if centers else None,
        "faces": faces,                        # 파일명 → [[x,y,w,h,점수]] (얼굴 후보, faces/<파일>.jpg 에 번호 표시)
        "faces_dir": str(out / "faces"),
    }
    (out / "prep.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    info = prepare(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps({k: v for k, v in info.items() if k != "faces"}, ensure_ascii=False, indent=1))
    print("얼굴 후보 있는 사진:", len(info["faces"]))
