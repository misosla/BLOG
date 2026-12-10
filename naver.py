"""Playwright로 네이버 블로그 스마트에디터 ONE에 글을 넣고 임시저장한다. 발행은 절대 하지 않는다.

로그인: browser_profile/ 에 세션 유지 (최초 1회 직접 로그인, '로그인 상태 유지' 체크).
"""
from __future__ import annotations

import json
import os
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
    "body": ".se-components-wrap",
    "component": ".se-components-wrap > .se-component:not(.se-documentTitle)",
    "btn_image": "button.se-image-toolbar-button",
    "btn_video": "button.se-video-toolbar-button",
    "btn_quote": "button.se-insert-quotation-default-toolbar-button",
    "btn_quote_select": "button.se-document-toolbar-select-option-button >> nth=0",  # 인용구 스타일 목록
    "opt_quote_style": "button.se-toolbar-option-insert-quotation-{style}-button",    # quotation_postit 등
    "opt_collage": "label[for='image-type-collage']",                                # 여러 장 → 콜라주
    "canvas_bottom": ".se-canvas-bottom",
    "btn_divider": "button.se-insert-horizontal-line-default-toolbar-button",
    "btn_place": "button.se-map-toolbar-button",
    "btn_link": "button.se-oglink-toolbar-button",                 # 링크 카드
    "btn_format": "button.se-text-format-toolbar-button",          # 문단 서식 드롭다운
    "opt_heading": "button.se-toolbar-option-text-format-sectionTitle-button",
    "opt_body": "button.se-toolbar-option-text-format-text-button",
    "btn_align": "button[class*='se-align-'][class*='-toolbar-button']",  # 정렬 드롭다운 (현재 정렬에 따라 클래스 바뀜)
    "opt_center": "button.se-toolbar-option-align-center-button",
    "btn_fontsize": "button.se-font-size-code-toolbar-button",
    "btn_bold": "button.se-bold-toolbar-button",
    "opt_fs": "button.se-toolbar-option-font-size-code-fs{size}-button",
    "save": "button[class*='save_btn']",
    "save_count": "button[class*='save_count_btn']",
    "publish": "button[class*='publish_btn']",  # 절대 클릭하지 않음 (확인용)
    # 결과 확인용 컴포넌트
    "c_image": ".se-components-wrap .se-component.se-image",
    "c_group": ".se-components-wrap .se-component.se-imageGroup",
    "c_video": ".se-components-wrap .se-component.se-video",
    "c_quote": ".se-components-wrap .se-component.se-quotation",
    "c_divider": ".se-components-wrap .se-component.se-horizontalLine",
    "c_place": ".se-components-wrap .se-component.se-placesMap",
    "c_link": ".se-components-wrap .se-component.se-oglink",
    "c_heading": ".se-components-wrap .se-component.se-sectionTitle",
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

    def scroll_shots(self, page: Page, label: str, max_shots: int = 20) -> None:
        """본문을 위에서부터 스크롤하며 화면 단위로 캡처 (검수용)."""
        # 에디터는 window 가 아니라 내부 컨테이너가 스크롤됨 → 실제 스크롤되는 조상 요소를 찾는다
        find = """() => {
            let e = document.querySelector('.se-components-wrap');
            while (e && e !== document.body) {
                const s = getComputedStyle(e).overflowY;
                if ((s === 'auto' || s === 'scroll') && e.scrollHeight > e.clientHeight + 10) {
                    e.setAttribute('data-shot-scroller', '1'); return [e.scrollHeight, e.clientHeight];
                }
                e = e.parentElement;
            }
            const d = document.scrollingElement; d.setAttribute('data-shot-scroller', '1');
            return [d.scrollHeight, window.innerHeight];
        }"""
        try:
            height, view = page.evaluate(find)
            step = max(view - 150, 300)
            for i, y in enumerate(range(0, height, step)):
                if i >= max_shots:
                    break
                page.evaluate(f"() => document.querySelector('[data-shot-scroller]').scrollTop = {y}")
                time.sleep(0.4)
                page.screenshot(path=str(self.dir / f"{label}-{i + 1:02d}.png"))
        except Exception as e:
            print(f"  (캡처 실패: {e})")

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
        # 로그인 페이지 주소의 ?url= 에도 blog.naver.com 이 들어있으므로 '시작'으로 판단
        page.wait_for_url(lambda u: u.startswith(("https://blog.naver.com", "https://m.blog.naver.com", "https://www.naver.com")),
                          timeout=300_000)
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
    return re.sub(r"[\s​‌‍﻿]+", "", unicodedata.normalize("NFC", s))


def _paste(page: Page, text: str) -> None:
    """클립보드 붙여넣기 후, 붙인 글의 마지막 줄이 화면에 반영될 때까지 기다린다(최대 5초).
    반영 전에 다음 동작을 하면 다음 블록이 앞 문단에 붙는 문제가 있었음."""
    pyperclip.copy(text)
    page.keyboard.press("Control+V")
    tail = _norm(next((l for l in reversed(text.splitlines()) if l.strip()), ""))[-12:]
    deadline = time.time() + 5
    time.sleep(0.3)
    while tail and time.time() < deadline:
        if tail in _norm(page.evaluate("() => document.querySelector('.se-content')?.innerText || ''")):
            break
        time.sleep(0.2)
    time.sleep(0.2)


def _new_line(page: Page, ed: Page | Frame) -> None:
    """마지막 줄에 글이 있으면 Enter 로 새 줄을 만들고, 실제로 빈 줄이 생겼는지 확인(최대 3회)."""
    for _ in range(3):
        if not _last_line_has_text(ed):
            break
        page.keyboard.press("Enter")
        time.sleep(0.3)
    if _last_line_has_text(ed):
        print("  (경고: 새 줄 만들기 확인 실패)", flush=True)
        return
    # 가운데 정렬 상태에선 Enter 후에도 캐럿이 앞 문단 끝에 남아 있는 경우가 있음(실측)
    # → 빈 마지막 줄을 직접 클릭해서 캐럿을 확실히 옮긴다
    last = ed.locator(f"{SEL['component']}:last-child.se-text .se-text-paragraph").last
    if last.count():
        try:
            last.click(timeout=3000)
        except Exception:
            last.click(force=True)
        time.sleep(0.2)


def _cursor_to_end(page: Page, ed: Page | Frame) -> None:
    """본문 맨 끝으로 커서 이동.

    스마트에디터는 자체 커서를 써서 DOM selection 으로 위치를 알 수 없다.
    본문 아래 빈 영역(.se-canvas-bottom)을 클릭하면 마지막 텍스트 끝으로 가거나,
    마지막이 사진/인용구/구분선이면 그 아래 새 텍스트 줄이 생긴다. (2026-12 실측)
    """
    bottom = ed.locator(SEL["canvas_bottom"]).first
    bottom.evaluate("e => e.scrollIntoView({block: 'center'})")
    time.sleep(0.2)
    bottom.click(force=True)
    time.sleep(0.3)
    page.keyboard.press("End")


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


def _upload_photos(page: Page, ed: Page | Frame, paths: list[Path]) -> None:
    """1장이면 일반 사진, 2장 이상이면 '사진 첨부 방식' 팝업에서 콜라주 선택."""
    comp = SEL["c_image"] if len(paths) == 1 else SEL["c_group"]
    before = ed.locator(comp).count()
    for attempt in range(4):  # 큰 GIF 등 앞 사진 처리 중이면 파일 선택창이 안 뜰 때가 있음(실측) → 기다렸다 재시도
        try:
            with page.expect_file_chooser(timeout=20000) as fc:
                _click_tool(page, ed, "btn_image")
            break
        except PWTimeout:
            if attempt == 3:
                raise
            print(f"  (사진 선택창 안 뜸, 재시도 {attempt + 1}/3)", flush=True)
            page.keyboard.press("Escape")
            time.sleep(5)
            _cursor_to_end(page, ed)
    fc.value.set_files([str(p) for p in paths])
    if len(paths) > 1:
        ed.locator(SEL["opt_collage"]).first.click(timeout=20000)
    _wait_count(ed, comp, before, f"사진 {', '.join(p.name for p in paths)}", timeout=120)


def _upload_video(page: Page, ed: Page | Frame, path: Path, title: str) -> None:
    """동영상 (2026-12-08 실측): 영상 버튼 → 업로더 팝업 '동영상 추가' → 파일 → 제목(필수) 입력
    → 업로드 끝날 때까지 대기 → '완료' → 본문에 영상 컴포넌트 생김."""
    before = ed.locator(SEL["c_video"]).count()
    _click_tool(page, ed, "btn_video")
    add = ed.locator("button.nvu_btn_append.nvu_local, button.nvu_btn_append.nvu_btn_local").first
    add.wait_for(timeout=15000)
    with page.expect_file_chooser(timeout=20000) as fc:
        add.click()
    fc.value.set_files(str(path))
    box = ed.locator("input.nvu_inp").first
    box.wait_for(timeout=30000)
    box.fill(title[:40])
    deadline = time.time() + 600
    submit = ed.locator("button.nvu_btn_submit").first
    state = ed.locator(".nvu_state").first  # 업로드 진행중 → 대표 이미지 추출중 → 업로드 완료 (실측 약 12초)
    while True:
        st = (state.inner_text() if state.count() else "").strip()
        if "완료" in st:
            break
        if "실패" in st or "오류" in st:
            raise RuntimeError(f"영상 업로드 실패: {path.name} ({st})")
        if time.time() > deadline:
            raise RuntimeError(f"영상 업로드 시간 초과: {path.name}")
        time.sleep(2)
    if not box.input_value().strip():  # 업로드 중 제목이 지워졌으면 다시
        box.fill(title[:40])
    submit.click()
    _wait_count(ed, SEL["c_video"], before, f"영상 {path.name}", timeout=120)
    time.sleep(1)


def _last_line_has_text(ed: Page | Frame) -> bool:
    return ed.evaluate("""() => {
      const comps = [...document.querySelectorAll('.se-components-wrap > .se-component')];
      const last = comps[comps.length - 1];
      if (!last || !last.classList.contains('se-text')) return false;
      const ps = last.querySelectorAll('.se-text-paragraph');
      return ps.length > 0 && ps[ps.length - 1].innerText.replace(/[\\s\\u200b]/g, '') !== '';
    }""")


def _set_bold(page: Page, ed: Page | Frame, on: bool) -> None:
    """툴바 B 버튼 상태를 보고 원하는 상태로 맞춘다 (입력 중 굵기 상속 방지)."""
    btn = ed.locator(SEL["btn_bold"]).first
    cls = btn.get_attribute("class") or ""
    active = "se-is-selected" in cls.split()
    if active != on:
        page.keyboard.press("Control+b")
        time.sleep(0.1)


def _choose(page: Page, ed: Page | Frame, button_key: str, option_sel: str) -> None:
    """툴바 드롭다운 열고 옵션 선택 (정렬, 글자 크기 등). 안 열리면 한 번 더 시도."""
    opt = ed.locator(option_sel).first
    for _ in range(3):
        _click_tool(page, ed, button_key)
        try:
            opt.wait_for(state="visible", timeout=2000)
            opt.click()
            time.sleep(0.2)
            return
        except PWTimeout:
            time.sleep(0.5)
    raise RuntimeError(f"툴바 메뉴 선택 실패: {button_key} → {option_sel}")


PHOTO_SIGNABLE = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif"}


def _uploadable(path: Path, tmp: Path, draft: Draft | None = None) -> Path:
    """올릴 파일 준비 (원본은 그대로, 필요하면 사본): 얼굴 모자이크 → 서명 → 형식 변환."""
    import mosaic

    name, ext = path.name, path.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}:
        boxes = draft.mosaic.get(name) if draft else None
        out = tmp / f"m_{path.stem}.jpg"
        n = mosaic.mosaic_file(path, out, boxes)
        if n:
            print(f"  모자이크 {n}곳: {path.name}", flush=True)
            path, ext = out, ".jpg"
    if draft and draft.signature and ext in PHOTO_SIGNABLE and name not in draft.signed:
        path = mosaic.sign_file(path, tmp / f"s_{Path(name).stem}{ext}", draft.signature)
        print(f"  서명 넣음: {name}", flush=True)
        ext = path.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".mp4", ".mov", ".avi", ".m4v"}:
        return path
    out = tmp / (path.stem + ".jpg")  # HEIC/WEBP → JPG
    with Image.open(path) as img:
        ImageOps.exif_transpose(img).convert("RGB").save(out, "JPEG", quality=92)
    return out


def _insert_block(page: Page, ed: Page | Frame, b: dict, draft: Draft, tmp: Path) -> None:
    t = b["type"]
    _cursor_to_end(page, ed)
    if t in ("text", "bold"):
        _new_line(page, ed)  # 앞 문단에 이어 붙지 않게 새 줄
    if t in ("text", "bold"):
        _set_bold(page, ed, False)
    if t == "text":
        _paste(page, b["text"].strip())
    elif t == "bold":  # 굵은 소제목 한 줄: 굵기 켜고 입력 → 새 줄 → 굵기 끄기 (B 버튼 se-is-selected 로 확인)
        _set_bold(page, ed, True)
        _paste(page, b["text"].strip())
        page.keyboard.press("Enter")
        _set_bold(page, ed, False)
    elif t == "photo":
        _upload_photos(page, ed, [_uploadable(p, tmp, draft) for p in draft.block_files(b)])
    elif t == "place":
        try:  # 지도 실패로 글 전체를 멈추지 않음 (검증표에 실패로 표시됨)
            _insert_place(page, ed, b["query"])
        except Exception as e:
            print(f"  ✘ 장소 첨부 실패: {e}", flush=True)
    elif t == "link":
        try:  # 링크 카드 실패로 글 전체를 멈추지 않음 (검증표에 표시)
            _insert_link(page, ed, b["url"])
        except Exception as e:
            print(f"  ✘ 링크 첨부 실패: {e}", flush=True)
    elif t == "video":
        _upload_video(page, ed, draft.media_path(b["file"]), b.get("title") or draft.title)
    elif t == "divider":
        before = ed.locator(SEL["c_divider"]).count()
        _click_tool(page, ed, "btn_divider")
        _wait_count(ed, SEL["c_divider"], before, "구분선", 10)
    elif t == "quote":  # 포스트잇 인용구: 첫 줄 기본 크기, 나머지 줄 작은 글씨(13)
        before = ed.locator(SEL["c_quote"]).count()
        _click_tool(page, ed, "btn_quote_select")
        time.sleep(0.3)
        ed.locator(SEL["opt_quote_style"].format(style=b.get("style", "quotation_postit"))).first.click()
        _wait_count(ed, SEL["c_quote"], before, "인용구", 10)
        first, *rest = b["text"].strip().split("\n")
        _paste(page, first)
        if rest:
            page.keyboard.press("Enter")
            _choose(page, ed, "btn_fontsize", SEL["opt_fs"].format(size=b.get("small_size", 13)))
            _paste(page, "\n".join(rest))


def _insert_link(page: Page, ed: Page | Frame, url: str) -> None:
    """링크 카드(oglink) (2026-12-10 실측): 링크 버튼 → URL 입력 → 검색 → 미리보기 뜨면 확인."""
    before = ed.locator(SEL["c_link"]).count()
    _click_tool(page, ed, "btn_link")
    popup = ed.locator(".se-popup-oglink").first
    try:
        popup.locator("input.se-popup-oglink-input").first.fill(url)
        popup.locator("button.se-popup-oglink-button").first.click()
        popup.locator(".se-popup-oglink-preview .se-oglink-title").first.wait_for(timeout=15000)
        popup.locator(".se-popup-button-confirm").first.click(timeout=5000)
        _wait_count(ed, SEL["c_link"], before, "링크", 15)
    finally:
        if popup.count() and popup.is_visible():
            popup.locator("button.se-popup-close-button").first.click()
            time.sleep(0.5)


def _insert_place(page: Page, ed: Page | Frame, query: str) -> None:
    before = ed.locator(SEL["c_place"]).count()
    _cursor_to_end(page, ed)
    _click_tool(page, ed, "btn_place")
    time.sleep(1)
    popup = ed.locator(".se-popup-placesMap")
    try:
        item = popup.locator(".se-place-map-search-result-item").first
        for attempt in range(3):  # 검색 결과가 가끔 안 뜸(실측) → 다시 검색
            box = popup.locator("input.react-autosuggest__input").first
            box.fill("")
            box.fill(query)
            time.sleep(0.5)
            popup.locator(".se-place-search-button").first.click()
            try:
                item.wait_for(timeout=7000)
                break
            except PWTimeout:
                print(f"  (장소 검색 결과 없음, 재시도 {attempt + 1}/3)", flush=True)
        else:
            raise RuntimeError(f"장소 검색 결과 없음: {query}")
        item.hover()
        item.locator(".se-place-add-button").first.click(timeout=5000)
        time.sleep(0.5)
        popup.locator(".se-popup-button-confirm").first.click(timeout=5000)
        _wait_count(ed, SEL["c_place"], before, "장소", 15)
    finally:
        if popup.count() and popup.first.is_visible():  # 실패 시 팝업이 남아 태그 입력까지 막지 않게
            close = popup.locator("button.se-popup-close-button, .se-popup-close")
            if close.count():
                close.first.click()
            else:
                page.keyboard.press("Escape")
            time.sleep(0.5)


# ---------- 확인 ----------

def _verify(ed: Page | Frame, draft: Draft) -> dict:
    """에디터 화면에 실제로 들어간 내용을 초안과 비교."""
    res: dict[str, tuple[str, str]] = {}
    title = ed.locator(".se-documentTitle").inner_text()
    res["제목"] = ("성공", "") if _norm(title) == _norm(draft.title) else ("실패", f"입력됨: {title!r}")

    body = _norm(ed.locator(SEL["body"]).inner_text().replace(title, "", 1))
    missing = [b["text"][:20] for b in draft.blocks if b["type"] in ("text", "bold", "quote")
               and _norm(b["text"]) not in body]
    fmt = []
    for t, key in (("quote", "c_quote"), ("divider", "c_divider")):
        want = sum(1 for b in draft.blocks if b["type"] == t)
        got = ed.locator(SEL[key]).count()
        if want and got < want:
            fmt.append(f"{t} {got}/{want}")
    text_comp = f"{SEL['component']}.se-text"
    bold_texts = _norm("".join(ed.locator(f"{text_comp} b, {text_comp} strong").all_inner_texts()))
    want_bold = _norm("".join(b["text"] for b in draft.blocks if b["type"] == "bold"))
    for b in draft.blocks:
        if b["type"] == "bold" and _norm(b["text"]) not in bold_texts:
            fmt.append(f"굵게 안 됨: {b['text'][:15]}")
    paras = [_norm(t) for t in ed.locator(f"{SEL['component']}.se-text .se-text-paragraph").all_inner_texts()]
    for b in draft.blocks:
        if b["type"] in ("text", "bold"):
            first = _norm(next((ln for ln in b["text"].split("\n") if ln.strip()), ""))
            if first and not any(p.startswith(first) for p in paras):
                fmt.append(f"앞 문단에 붙음: {b['text'][:15]}")
    extra = bold_texts.replace(want_bold, "", 1) if want_bold in bold_texts else ""
    if extra:
        fmt.append(f"의도하지 않은 굵은 글씨: {extra[:20]}")
    centered = ed.locator(f"{SEL['component']} .se-text-paragraph-align-center").count()
    if draft.align == "center" and not centered:
        fmt.append("가운데 정렬 안 됨")
    if missing or fmt:
        res["본문 및 서식"] = ("실패", "; ".join(filter(None, [
            f"누락 문단: {missing}" if missing else "", f"서식: {fmt}" if fmt else ""])))
    else:
        res["본문 및 서식"] = ("성공", "")

    photos = [b for b in draft.blocks if b["type"] == "photo"]
    singles = sum(1 for b in photos if len(draft.block_files(b)) == 1)
    groups = len(photos) - singles
    got_s, got_g = ed.locator(SEL["c_image"]).count(), ed.locator(SEL["c_group"]).count()
    if not photos:
        res["사진"] = ("해당 없음", "")
    elif (got_s, got_g) == (singles, groups):
        res["사진"] = ("성공", f"{sum(len(draft.block_files(b)) for b in photos)}장 (콜라주 {groups}개)")
    else:
        res["사진"] = ("실패", f"사진 {got_s}/{singles}, 콜라주 {got_g}/{groups}")
    want_v = sum(1 for b in draft.blocks if b["type"] == "video")
    got_v = ed.locator(SEL["c_video"]).count()
    res["영상"] = ("해당 없음", "") if not want_v else (("성공", "") if got_v == want_v else ("실패", f"{got_v}/{want_v}개"))
    want_l = sum(1 for b in draft.blocks if b["type"] == "link")
    if want_l:
        got_l = ed.locator(SEL["c_link"]).count()
        res["링크 카드"] = ("성공", f"{got_l}개") if got_l >= want_l else ("실패", f"{got_l}/{want_l}개")

    if draft.tags:
        ok = all(_norm(f"#{t}") in body for t in draft.tags)
        res["태그"] = ("성공", "본문 하단 해시태그") if ok else ("실패", "본문에 해시태그 없음")
    else:
        res["태그"] = ("해당 없음", "")
    want_places = (1 if draft.place else 0) + sum(b["type"] == "place" for b in draft.blocks)
    if want_places:
        got = ed.locator(SEL["c_place"]).count()
        res["장소 및 지도"] = ("성공", f"{got}개") if got >= want_places else ("실패", f"지도 {got}/{want_places}개")
    else:
        res["장소 및 지도"] = ("해당 없음", "")
    return res


def _save_count(page: Page, ed: Page | Frame) -> int | None:
    for root in (page, ed):
        loc = root.locator(SEL["save_count"])
        if loc.count():
            m = re.search(r"\d+", loc.first.inner_text())
            return int(m.group()) if m else None
    return None


def _saved_list_top(page: Page, ed: Page | Frame) -> tuple[str, str] | None:
    """'저장 글' 목록을 열어 맨 위 글의 (제목, 날짜)만 읽고 닫는다. 목록 항목은 절대 클릭하지 않음 (불러오기/삭제 방지)."""
    try:
        root = page if page.locator(SEL["save_count"]).count() else ed
        root.locator(SEL["save_count"]).first.click()
        for r in (page, ed):
            item = r.locator("ul[aria-label='임시저장된 글'] li").first
            try:
                item.wait_for(timeout=5000)
            except PWTimeout:
                continue
            title = item.locator("strong").first.inner_text()
            date = item.locator("span[class*='date']").first.inner_text()
            return title, date
        return None
    except Exception:
        return None
    finally:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass


def _is_recent(date_text: str, minutes: int = 15) -> bool:
    from datetime import datetime
    try:
        t = datetime.strptime(date_text.strip(), "%Y.%m.%d %H:%M")
    except ValueError:
        return False
    return abs((datetime.now() - t).total_seconds()) <= minutes * 60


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

            time.sleep(2)  # 에디터 초기화 대기
            print("▶ 제목 입력")
            ed.locator(SEL["title"]).first.click()
            _paste(page, draft.title)

            # 본문 첫 줄에서 정렬/글자 크기 설정 → 이후 줄에도 유지됨 (실측)
            ed.locator(f"{SEL['component']}.se-text .se-text-paragraph").first.click()
            if draft.align == "center":
                _choose(page, ed, "btn_align", SEL["opt_center"])
            if draft.font_size:
                _choose(page, ed, "btn_fontsize", SEL["opt_fs"].format(size=draft.font_size))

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
                _new_line(page, ed)
                _set_bold(page, ed, False)
                _paste(page, " ".join(f"#{t}" for t in draft.tags))

            res = _verify(ed, draft)
            log.shot(page, "입력완료")
            log.scroll_shots(page, "본문")

            if dry_run:
                res["임시저장"] = ("해당 없음", "테스트 모드 - 저장 안 함")
                print(_report(res), flush=True)
                if not os.getenv("BLOG_NO_WAIT"):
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
                if before is not None and after is not None and after > before:
                    res["임시저장"] = ("성공", f"저장 글 {before}→{after}")
                else:
                    # 입력이 길면 네이버 자동저장이 먼저 목록에 올려서 수가 안 늘 수 있음 → 목록 맨 위 제목·시간으로 확인
                    top = _saved_list_top(page, ed)
                    if top and top[0].strip() == draft.title.strip() and _is_recent(top[1]):
                        res["임시저장"] = ("성공", f"저장 글 맨 위에서 확인 ({top[1]}, 수 {before}→{after})")
                    elif before is not None and after is not None:
                        res["임시저장"] = ("실패", f"저장 글 수 변화 없음 ({before}), 목록 맨 위: {top}")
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
