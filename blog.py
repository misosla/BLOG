"""네이버 블로그 비서 - 명령 모음.

  python blog.py photos                    사진 폴더의 새 사진 확인
  python blog.py login                     네이버 로그인 (최초 1회)
  python blog.py inspect                   에디터 화면 구조 점검 → logs/
  python blog.py save <draft.json> --dry-run   입력만 하고 저장 직전에 멈춤 (테스트)
  python blog.py save <draft.json>         입력 → 임시저장 → 확인 → 사진 정리
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
sys.stdout.reconfigure(encoding="utf-8")


def env(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        sys.exit(f".env 에 {name} 를 설정하세요.")
    return v


def main() -> None:
    ap = argparse.ArgumentParser(description="네이버 블로그 비서")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("photos")
    sub.add_parser("login")
    sub.add_parser("inspect")
    s = sub.add_parser("save")
    s.add_argument("draft", type=Path)
    s.add_argument("--dry-run", action="store_true", help="저장 버튼 누르기 직전에 멈춤")
    s.add_argument("--keep-photos", action="store_true", help="성공해도 사진을 옮기지 않음")
    args = ap.parse_args()

    if args.cmd == "photos":
        from draft import scan_folders

        folders = scan_folders(Path(env("PHOTO_DIR")))
        for name, items in folders.items():
            bad = [i for i in items if i["status"] != "ok"]
            print(f"[{name}] {len(items)}개" + (f" — 확인 필요 {len(bad)}개" if bad else ""))
            for i in bad:
                print(f"   {i['file']}: {i['status']}")
        if not folders:
            print("새 사진 없음")
        return

    from draft import Draft, move_used
    import naver

    if args.cmd == "login":
        naver.login(env("NAVER_BLOG_ID"))
    elif args.cmd == "inspect":
        naver.inspect(env("NAVER_BLOG_ID"))
    elif args.cmd == "save":
        draft = Draft.load(args.draft)
        blanks = [b["text"] for b in draft.blocks if "【" in b.get("text", "")] + (["제목"] if "【" in draft.title else [])
        if blanks and not args.dry_run:
            sys.exit("✘ 아직 채우지 않은 【...】 칸이 있어 저장하지 않았습니다:\n  - "
                     + "\n  - ".join(t.splitlines()[0][:40] for t in blanks))
        ok, log_dir = naver.save_draft(draft, env("NAVER_BLOG_ID"), args.dry_run)
        photo_dir = os.getenv("PHOTO_DIR", "").strip()
        if ok and not args.dry_run and not args.keep_photos and photo_dir:
            moved = move_used(draft.media_files(), Path(photo_dir))
            print(f"✔ 사용한 사진 {len(moved)}개를 '다 쓴 사진' 폴더로 옮겼습니다.")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
