"""초안(draft.json) 형식과 사진 폴더 관리."""
from __future__ import annotations

import json
import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

try:  # 아이폰 HEIC 지원
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".m4v"}
USED_DIR_NAME = "다 쓴 사진"

# 블록 종류: text(본문) / heading(소제목) / quote(인용구) / divider(구분선) / photo / video
BLOCK_TYPES = {"text", "heading", "quote", "divider", "photo", "video"}


@dataclass
class Draft:
    title: str
    blocks: list[dict]
    tags: list[str] = field(default_factory=list)
    place: str | None = None          # 지도에 첨부할 장소 검색어 (없으면 해당 없음)
    media_dir: str = ""               # photo/video 블록의 file 이 상대경로면 이 폴더 기준

    @classmethod
    def load(cls, path: Path) -> "Draft":
        data = json.loads(path.read_text(encoding="utf-8"))
        draft = cls(**data)
        draft.validate()
        return draft

    def media_path(self, name: str) -> Path:
        p = Path(name)
        return p if p.is_absolute() else Path(self.media_dir) / p

    def media_files(self) -> list[Path]:
        return [self.media_path(b["file"]) for b in self.blocks if b["type"] in ("photo", "video")]

    def validate(self) -> None:
        if not self.title.strip():
            raise ValueError("제목이 비어 있습니다.")
        for i, b in enumerate(self.blocks, 1):
            if b.get("type") not in BLOCK_TYPES:
                raise ValueError(f"{i}번째 블록 type 이 잘못됨: {b.get('type')}")
            if b["type"] in ("photo", "video"):
                if not self.media_path(b["file"]).exists():
                    raise ValueError(f"파일 없음: {self.media_path(b['file'])}")
            elif b["type"] != "divider" and not b.get("text", "").strip():
                raise ValueError(f"{i}번째 블록 text 가 비어 있음")


# ---------- 사진 폴더 ----------

def _is_cloud_only(path: Path) -> bool:
    """원드라이브/구글드라이브에서 아직 PC로 내려받지 않은(클라우드 전용) 파일인지."""
    attrs = getattr(os.stat(path), "st_file_attributes", 0)
    recall = 0x00400000 | 0x00040000  # RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN
    return bool(attrs & (recall | stat.FILE_ATTRIBUTE_OFFLINE))


def scan_media(folder: Path) -> list[dict]:
    """사진 폴더의 새 사진/영상 목록과 상태(ok / cloud_only / broken)."""
    items = []
    for p in sorted(folder.iterdir()):
        ext = p.suffix.lower()
        if not p.is_file() or ext not in PHOTO_EXTS | VIDEO_EXTS:
            continue
        status = "ok"
        if _is_cloud_only(p):
            status = "cloud_only"
        elif ext in PHOTO_EXTS:
            try:
                with Image.open(p) as img:
                    img.verify()
            except Exception:
                status = "broken"
        items.append({"file": p.name, "kind": "video" if ext in VIDEO_EXTS else "photo", "status": status})
    return items


def move_used(files: list[Path], photo_dir: Path) -> list[Path]:
    """사용한 사진을 '다 쓴 사진/<날짜>' 폴더로 옮기고, 실제로 옮겨졌는지 확인."""
    from datetime import date

    dest_dir = photo_dir / USED_DIR_NAME / date.today().isoformat()
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved = []
    for f in files:
        if f.parent.resolve() != photo_dir.resolve():
            continue  # 사진 폴더 밖 파일은 건드리지 않음
        dest = dest_dir / f.name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{f.stem}_{n}{f.suffix}"
            n += 1
        size = f.stat().st_size
        shutil.move(str(f), str(dest))
        if not dest.exists() or dest.stat().st_size != size or f.exists():
            raise RuntimeError(f"사진 이동 확인 실패: {f.name}")
        moved.append(dest)
    return moved
