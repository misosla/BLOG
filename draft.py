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

# 블록 종류:
#   text(본문) / bold(굵은 소제목 한 줄) / quote(포스트잇 인용구: 첫 줄 크게, 나머지 작게) / divider(구분선)
#   photo: {"file": "a.jpg"} 1장  또는  {"files": ["a.jpg", "b.jpg"]} 2~3장 콜라주
#   video: {"file": "a.mov"}
#   place: {"query": "가게 이름"} 지도를 이 위치에 첨부 (본문 중간에 넣고 싶을 때)
#   link: {"url": "https://..."} 네이버 '링크' 버튼으로 미리보기 카드 삽입
BLOCK_TYPES = {"text", "bold", "quote", "divider", "photo", "video", "place", "link"}


@dataclass
class Draft:
    title: str
    blocks: list[dict]
    tags: list[str] = field(default_factory=list)
    place: str | None = None          # 지도에 첨부할 장소 검색어 (없으면 해당 없음)
    media_dir: str = ""               # photo/video 블록의 file 이 상대경로면 이 폴더 기준
    align: str = "center"             # 본문 정렬 (center / left)
    font_size: int | None = None      # 본문 글자 크기 (None = 기본 15)
    # 얼굴 모자이크: {"파일명": [[x, y, w, h], ...]} (0~1 비율). 검수해서 정한 영역만 모자이크.
    # 목록에 없는 사진은 자동 검출된 얼굴을 전부 모자이크 (놓치는 것보다 과하게 가리는 쪽이 안전)
    mosaic: dict = field(default_factory=dict)
    # 사진 정중앙 서명 글씨 (사용자 요청: 항상 가운데). 이미 서명이 들어 있는 사진은 signed 에 파일명 → 건너뜀
    signature: str | None = "@hamimulso"
    signed: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Draft":
        data = json.loads(path.read_text(encoding="utf-8"))
        for b in data.get("blocks", []):
            if b.get("type") == "heading":  # 예전 형식 호환
                b["type"] = "bold"
        draft = cls(**data)
        draft.validate()
        return draft

    def media_path(self, name: str) -> Path:
        p = Path(name)
        return p if p.is_absolute() else Path(self.media_dir) / p

    def block_files(self, b: dict) -> list[Path]:
        names = b.get("files") or ([b["file"]] if b.get("file") else [])
        return [self.media_path(n) for n in names]

    def media_files(self) -> list[Path]:
        return [p for b in self.blocks if b["type"] in ("photo", "video") for p in self.block_files(b)]

    def validate(self) -> None:
        if not self.title.strip():
            raise ValueError("제목이 비어 있습니다.")
        for i, b in enumerate(self.blocks, 1):
            if b.get("type") not in BLOCK_TYPES:
                raise ValueError(f"{i}번째 블록 type 이 잘못됨: {b.get('type')}")
            if b["type"] in ("photo", "video"):
                files = self.block_files(b)
                if not files:
                    raise ValueError(f"{i}번째 블록에 파일이 없음")
                if b["type"] == "video" and len(files) != 1:
                    raise ValueError(f"{i}번째 영상 블록은 파일 1개만")
                if len(files) > 3:
                    raise ValueError(f"{i}번째 사진 묶음은 최대 3장 (평소 스타일)")
                for f in files:
                    if not f.exists():
                        raise ValueError(f"파일 없음: {f}")
            elif b["type"] == "place":
                if not b.get("query", "").strip():
                    raise ValueError(f"{i}번째 장소 블록 query 가 비어 있음")
            elif b["type"] == "link":
                if not b.get("url", "").startswith(("http://", "https://")):
                    raise ValueError(f"{i}번째 링크 블록 url 이 잘못됨")
            elif b["type"] != "divider" and not b.get("text", "").strip():
                raise ValueError(f"{i}번째 블록 text 가 비어 있음")


# ---------- 사진 폴더 ----------

def _is_cloud_only(path: Path) -> bool:
    """원드라이브/구글드라이브에서 아직 PC로 내려받지 않은(클라우드 전용) 파일인지."""
    attrs = getattr(os.stat(path), "st_file_attributes", 0)
    recall = 0x00400000 | 0x00040000  # RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN
    return bool(attrs & (recall | stat.FILE_ATTRIBUTE_OFFLINE))


def scan_folders(photo_dir: Path) -> dict[str, list[dict]]:
    """PHOTO_DIR 아래 글별 폴더(예: 블로그/비엔씨) + 최상위에 바로 둔 사진. '다 쓴 사진' 제외."""
    out = {}
    top = scan_media(photo_dir)
    if top:
        out["."] = top
    for d in sorted(p for p in photo_dir.iterdir() if p.is_dir() and p.name != USED_DIR_NAME):
        items = scan_media(d)
        if items:
            out[d.name] = items
    return out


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
    """사용한 사진을 '다 쓴 사진/<날짜>[/<글 폴더>]' 로 옮기고, 실제로 옮겨졌는지 확인.
    글 폴더(PHOTO_DIR 바로 아래 하위 폴더)가 이동 후 완전히 비면 빈 폴더만 정리한다."""
    from datetime import date

    root = photo_dir.resolve()
    base = photo_dir / USED_DIR_NAME / date.today().isoformat()
    moved, emptied = [], set()
    for f in files:
        parent = f.parent.resolve()
        if parent == root:
            dest_dir = base
        elif parent.parent == root and parent.name != USED_DIR_NAME:
            dest_dir = base / parent.name
            emptied.add(parent)
        else:
            continue  # 사진 폴더 밖 파일은 건드리지 않음
        dest_dir.mkdir(parents=True, exist_ok=True)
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
    for d in emptied:
        if d.exists() and not any(d.iterdir()):
            d.rmdir()  # 비어 있을 때만 (사진이 남아 있으면 그대로 둠)
    return moved
