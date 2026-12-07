"""Playwright로 네이버 블로그 스마트에디터 ONE에 글을 넣고 임시저장한다. 발행은 절대 하지 않는다.

로그인: browser_profile/ 에 세션 유지 (최초 1회 직접 로그인, '로그인 상태 유지' 체크).
"""
from __future__ import annotations

import json
import re
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import pyperclip
from PIL import Image, ImageOps
from playwright.sync_api import Frame, Page, TimeoutError as PWTimeout, sync_playwright

from draft import Draft

ROOT = Path(__file__).parent
PROFILE_DIR = ROOT / "browser_profile"
LOG_ROOT = ROOT / "logs"
WRITE_URL = "https://blog.naver.com/{blog_id}/postwrite"

# 스마트에디터 셀렉터. 네이버 화면이 바뀌면 `python blog.py inspect` 결과를 보고 여기만 고친다.
SEL = {
    "editor": ".se-content",
    "title": ".se-documentTitle .se-text-paragraph",
    "body": ".se-main-container",
    "component": ".se-main-container .se-component",
    "btn_image": "button.se-image-toolbar-button",
    "btn_video": "button.se-video-toolbar-button",
    "btn_quote": "button.se-insert-quotation-default-toolbar-button",
    "btn_divider": "button.se-insert-horizontal-line-default-toolbar-button",
    "btn_place": "button.se-map-toolbar-button",
    "btn_heading": None,  # inspect 후 확정
    "save": "button[class*='save_btn']",
    "publish": "button[class*='publish_btn']",  # 절대 클릭하지 않음 (확인용)
    # 결과 확인용 컴포넌트
    "c_image": ".se-main-container .se-component.se-image",
    "c_video": ".se-main-container .se-component.se-video",
    "c_quote": ".se-main-container .se-component.se-quotation",
    "c_divider": ".se-main-container .se-component.se-horizontalLine",
    "c_place": ".se-main-container .se-component.se-placesMap",
    "c_heading": ".se-main-container .se-component.se-sectionTitle",
}
POPUP_CLOSERS = [".se-popup-button-cancel", ".se-help-panel-close-button"]


class Logger:
    def __init__(self, name: str):
        self.dir = LOG_ROOT / f"{datetime.now():%Y%m%d-%H%M%S}-{name}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.n = 0

    def shot(self, page: Page, label: str) -> None:
        self.n += 1
        page.screenshot(path=str(self.dir / f"{self.n:02d}-{label}.png"), full_page=True)

    def write(self, name: str, text: str) -> None:
        (self.dir / name).write_text(text, encoding="utf-8")


# ---------- 브라우저 / 에디터 열기 ----------

def _launch(pw):
    PROFILE_DIR.mkdir(exist_ok=True)
    ctx = pw.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        headless=False,
        viewport={"width": 1400, "height": 900},
        locale="ko-KR",
        args=["--disable-blink-features=AutomationControlled"],
    )
    return ctx, (ctx.pages[0] if ctx.pages else ctx.new_page())


def _open_editor(page: Page, blog_id: str) -> Page | Frame:
    page.goto(WRITE_URL.format(blog_id=blog_id))
    if "nid.naver.com" in page.url:
        print("▶ 열린 브라우저에서 네이버 로그인을 해주세요. ('로그인 상태 유지' 꼭 체크! 최대 5분 대기)")
        page.wait_for_url(re.compile(r"blog\.naver\.com"), timeout=300_000)
        page.goto(WRITE_URL.format(blog_id=blog_id))

    deadline = time.time() + 60
    while time.time() < deadline:
        for f in page.frames:
            try:
                if f.locator(SEL["editor"]).count():
                    _close_popups(f)
                    return f
            except Exception:
                pass
        time.sleep(0.5)
    raise RuntimeError("에디터를 찾지 못했습니다 → `python blog.py inspect` 로 화면 구조를 확인하세요.")


def _close_popups(ed: Page | Frame) -> None:
    for sel in POPUP_CLOSERS:
        try:
            ed.locator(sel).first.click(timeout=2500)
        except PWTimeout:
            pass


def login(blog_id: str) -> None:
    with sync_playwright() as pw:
        ctx, page = _launch(pw)
        _open_editor(page, blog_id)
        print("✔ 로그인 확인 완료 (에디터 열림).")
        ctx.close()


# ---------- 점검 (inspect) ----------

INSPECT_JS = """
() => {
  const out = {buttons: [], components: [], classes: {}};
  document.querySelectorAll('button').forEach(b => {
    const r = b.getBoundingClientRect();
    if (r.width && r.height) out.buttons.push({cls: b.className, text: (b.innerText||'').trim().slice(0,30),
      title: b.title || b.getAttribute('aria-label') || '', name: b.dataset.name || ''});
  });
  document.querySelectorAll('.se-component').forEach(c => out.components.push(c.className));
  document.querySelectorAll('[class*="se-"]').forEach(e =>
    e.classList.forEach(c => { if (c.startsWith('se-')) out.classes[c] = (out.classes[c]||0)+1; }));
  return out;
}
"""


def inspect(blog_id: str) -> Path:
    """에디터를 열어 실제 버튼/구조를 logs/ 에 저장. 셀렉터가 맞는지도 확인한다."""
    log = Logger("inspect")
    with sync_playwright() as pw:
        ctx, page = _launch(pw)
        ed = _open_editor(page, blog_id)
        time.sleep(2)
        log.shot(page, "editor")
        info = {"url": page.url, "editor_frame": ed.url if isinstance(ed, Frame) else "page", "frames": []}
        for f in page.frames:
            try:
                info["frames"].append({"url": f.url, **f.evaluate(INSPECT_JS)})
            except Exception as e:
                info["frames"].append({"url": f.url, "error": str(e)})
        info["selector_check"] = {}
        for k, s in SEL.items():
            if s and k.startswith(("btn_", "title", "body", "save", "publish", "editor")):
                info["selector_check"][k] = ed.locator(s).count() + (page.locator(s).count() if ed != page.main_frame else 0)
        log.write("structure.json", json.dumps(info, ensure_ascii=False, indent=2))
        ctx.close()
    print(f"✔ 점검 결과: {log.dir}")
    for k, v in info["selector_check"].items():
        print(f"  {'✔' if v else '✘'} {k}: {v}")
    return log.dir


# ---------- 입력 ----------

def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", s))


def _paste(page: Page, text: str) -> None:
    pyperclip.copy(text)
    page.keyboard.press("Control+V")
    time.sleep(0.5)


def _cursor_to_end(page: Page, ed: Page | Frame) -> None:
    """본문 맨 끝 텍스트 줄로 커서 이동. 마지막이 사진 등이면 그 아래 새 줄을 만든다."""
    comps = ed.locator(SEL["component"])
    last = comps.last
    cls = last.get_attribute("class") or ""
    if "se-text" in cls.split():
        last.locator(".se-text-paragraph").last.click()
        page.keyboard.press("Control+End")
    else:
        last.click()
        page.keyboard.press("Enter")
    time.sleep(0.2)


def _wait_count(ed: Page | Frame, sel: str, before: int, what: str, timeout: float = 90) -> None:
    deadline = time.time() + timeout
    while ed.locator(sel).count() <= before:
        if time.time() > deadline:
            raise RuntimeError(f"{what} 첨부 확인 실패")
        time.sleep(0.5)
    time.sleep(1)


def _click_tool(page: Page, ed: Page | Frame, key: str) -> None:
    sel = SEL[key]
    if not sel or not ed.locator(sel).count():
        raise RuntimeError(f"에디터 버튼을 못 찾음: {key} (inspect 필요)")
    ed.locator(sel).first.click()


def _upload(page: Page, ed: Page | Frame, path: Path, kind: str) -> None:
    comp = SEL["c_image" if kind == "photo" else "c_video"]
    before = ed.locator(comp).count()
    with page.expect_file_chooser() as fc:
        _click_tool(page, ed, "btn_image" if kind == "photo" else "btn_video")
    fc.value.set_files(str(path))
    _wait_count(ed, comp, before, f"{kind} {path.name}", timeout=300 if kind == "video" else 90)


def _uploadable(path: Path, tmp: Path) -> Path:
    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".mp4", ".mov", ".avi", ".m4v"}:
        return path
    out = tmp / (path.stem + ".jpg")  # HEIC/WEBP → JPG
    with Image.open(path) as img:
        ImageOps.exif_transpose(img).convert("RGB").save(out, "JPEG", quality=92)
    return out


def _insert_block(page: Page, ed: Page | Frame, b: dict, draft: Draft, tmp: Path) -> None:
    t = b["type"]
    _cursor_to_end(page, ed)
    if t == "text":
        _paste(page, b["text"].strip())
        page.keyboard.press("Enter")
    elif t in ("photo", "video"):
        _upload(page, ed, _uploadable(draft.media_path(b["file"]), tmp), t)
    elif t == "divider":
        before = ed.locator(SEL["c_divider"]).count()
        _click_tool(page, ed, "btn_divider")
        _wait_count(ed, SEL["c_divider"], before, "구분선", 10)
    elif t == "quote":
        before = ed.locator(SEL["c_quote"]).count()
        _click_tool(page, ed, "btn_quote")
        _wait_count(ed, SEL["c_quote"], before, "인용구", 10)
        ed.locator(SEL["c_quote"]).last.locator(".se-text-paragraph").first.click()
        _paste(page, b["text"].strip())
    elif t == "heading":
        if SEL["btn_heading"]:
            _click_tool(page, ed, "btn_heading")
        _paste(page, b["text"].strip())
        page.keyboard.press("Enter")


def _insert_place(page: Page, ed: Page | Frame, query: str) -> None:
    before = ed.locator(SEL["c_place"]).count()
    _cursor_to_end(page, ed)
    _click_tool(page, ed, "btn_place")
    box = ed.locator(".se-place-search-input, input[placeholder*='장소']").first
    box.fill(query)
    box.press("Enter")
    ed.locator(".se-place-map-search-result-item, .se-place-search-result li").first.click(timeout=10000)
    ed.locator("button.se-place-add-button, button:has-text('추가')").first.click(timeout=5000)
    ed.locator("button.se-popup-button-confirm, button:has-text('확인')").first.click(timeout=5000)
    _wait_count(ed, SEL["c_place"], before, "장소", 15)


# ---------- 확인 ----------

def _verify(ed: Page | Frame, draft: Draft) -> dict:
    """에디터 화면에 실제로 들어간 내용을 초안과 비교."""
    res: dict[str, tuple[str, str]] = {}
    title = ed.locator(".se-documentTitle").inner_text()
    res["제목"] = ("성공", "") if _norm(title) == _norm(draft.title) else ("실패", f"입력됨: {title!r}")

    body = _norm(ed.locator(SEL["body"]).inner_text())
    missing = [b["text"][:20] for b in draft.blocks if b["type"] in ("text", "heading", "quote")
               and _norm(b["text"]) not in body]
    fmt = []
    for t, key in (("quote", "c_quote"), ("divider", "c_divider"), ("heading", "c_heading")):
        want = sum(1 for b in draft.blocks if b["type"] == t)
        got = ed.locator(SEL[key]).count()
        if want and got < want:
            fmt.append(f"{t} {got}/{want}")
    if missing or fmt:
        res["본문 및 서식"] = ("실패", "; ".join(filter(None, [
            f"누락 문단: {missing}" if missing else "", f"서식: {fmt}" if fmt else ""])))
    else:
        res["본문 및 서식"] = ("성공", "")

    for kind, label, key in (("photo", "사진", "c_image"), ("video", "영상", "c_video")):
        want = sum(1 for b in draft.blocks if b["type"] == kind)
        got = ed.locator(SEL[key]).count()
        res[label] = ("해당 없음", "") if not want else (("성공", "") if got == want else ("실패", f"{got}/{want}장"))

    if draft.tags:
        ok = all(_norm(f"#{t}") in body for t in draft.tags)
        res["태그"] = ("성공", "본문 하단 해시태그") if ok else ("실패", "본문에 해시태그 없음")
    else:
        res["태그"] = ("해당 없음", "")
    if draft.place:
        res["장소 및 지도"] = ("성공", "") if ed.locator(SEL["c_place"]).count() else ("실패", "지도 컴포넌트 없음")
    else:
        res["장소 및 지도"] = ("해당 없음", "")
    return res


def _save_count(page: Page, ed: Page | Frame) -> int | None:
    for root in (page, ed):
        loc = root.locator(SEL["save"])
        if loc.count():
            m = re.search(r"\d+", loc.first.inner_text())
            return int(m.group()) if m else None
    return None


def _report(res: dict) -> str:
    lines = ["| 확인 항목 | 처리 결과 | 비고 |", "|---|---|---|"]
    lines += [f"| {k} | {v[0]} | {v[1]} |" for k, v in res.items()]
    return "\n".join(lines)


# ---------- 메인: 입력 → (dry-run 이면 멈춤) → 임시저장 → 확인 ----------

def save_draft(draft: Draft, blog_id: str, dry_run: bool) -> tuple[bool, Path]:
    """반환: (모든 항목 성공 여부, 로그 폴더). 발행 버튼은 절대 누르지 않는다."""
    log = Logger("dryrun" if dry_run else "save")
    res: dict = {}
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmpdir:
        ctx, page = _launch(pw)
        try:
            ed = _open_editor(page, blog_id)

            print("▶ 제목 입력")
            ed.locator(SEL["title"]).first.click()
            _paste(page, draft.title)

            for i, b in enumerate(draft.blocks, 1):
                print(f"▶ 본문 {i}/{len(draft.blocks)} [{b['type']}]")
                _insert_block(page, ed, b, draft, Path(tmpdir))

            if draft.place:
                print(f"▶ 장소 첨부: {draft.place}")
                try:
                    _insert_place(page, ed, draft.place)
                except Exception as e:
                    print(f"  ✘ 장소 첨부 실패: {e}")

            if draft.tags:
                _cursor_to_end(page, ed)
                _paste(page, " ".join(f"#{t}" for t in draft.tags))

            res = _verify(ed, draft)
            log.shot(page, "입력완료")

            if dry_run:
                res["임시저장"] = ("해당 없음", "테스트 모드 - 저장 안 함")
                print(_report(res), flush=True)
                print("\n테스트 모드: 저장하지 않았습니다. 브라우저 화면을 확인한 뒤 창을 닫아주세요. (최대 30분)", flush=True)
                try:
                    page.wait_for_event("close", timeout=30 * 60_000)
                except PWTimeout:
                    pass
            else:
                before = _save_count(page, ed)
                print("▶ 임시저장")
                root = page if page.locator(SEL["save"]).count() else ed
                root.locator(SEL["save"]).first.click()
                time.sleep(3)
                after = _save_count(page, ed)
                log.shot(page, "저장후")
                if before is not None and after is not None:
                    res["임시저장"] = ("성공", f"저장 글 {before}→{after}") if after > before else ("실패", f"저장 글 수 변화 없음 ({before})")
                else:
                    res["임시저장"] = ("확인 필요", "저장 글 수를 읽지 못함 - 네이버 '저장 글'에서 직접 확인")
        except Exception as e:
            res["오류"] = ("실패", str(e))
            try:
                log.shot(page, "오류")
            except Exception:
                pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    report = _report(res)
    log.write("report.md", report)
    if not dry_run:
        print(report)
    ok = bool(res) and all(v[0] in ("성공", "해당 없음") for v in res.values())
    print(f"\n{'✔ 모두 성공' if ok else '✘ 실패/확인 필요 항목 있음'} — 로그: {log.dir}")
    return ok, log.dir
