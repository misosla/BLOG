r"""블로그 비서 웹페이지 (내 PC에서 실행, 같은 와이파이의 폰에서도 접속).

  .\.venv\Scripts\python web.py

흐름: 사진+메모 올리기(요청됨) → 클로드코드가 초안 작성(초안 완료) → 확인/수정 → 테스트 / 임시저장
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv, set_key
from flask import Flask, abort, jsonify, redirect, render_template, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

import auto
from draft import PHOTO_EXTS, VIDEO_EXTS

ROOT = Path(__file__).parent
POSTS = ROOT / "posts"
ENV = ROOT / ".env"
PORT = 8000

load_dotenv(ENV)
TOKEN = os.getenv("WEB_TOKEN", "").strip()
if not TOKEN:
    TOKEN = secrets.token_urlsafe(8)
    ENV.touch()
    set_key(str(ENV), "WEB_TOKEN", TOKEN, quote_mode="never")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024**3  # 영상 포함 최대 2GB
save_lock = threading.Lock()

STATUS_LABEL = {
    "requested": "요청됨 · 곧 자동으로 글을 써요",
    "writing": "✍️ 글 쓰는 중… (몇 분 걸려요)",
    "revise": "수정 요청됨 · 곧 자동으로 고쳐요",
    "drafted": "초안 완료 · 확인해 주세요",
    "saving": "네이버 입력 중…",
    "saved": "임시저장 완료 ✔",
    "failed": "실패 · 로그 확인",
    "tested": "테스트 완료",
}


# ---------- 공통 ----------

@app.before_request
def check_token():
    if request.endpoint == "static":
        return
    if request.args.get("t") == TOKEN:
        if request.method == "GET" and request.endpoint != "media":
            resp = redirect(request.path)
            resp.set_cookie("t", TOKEN, max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
            return resp
        return
    if request.cookies.get("t") != TOKEN:
        return "접속 주소가 올바르지 않아요. PC 화면의 QR/주소로 다시 들어와 주세요.", 403


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # 실제 전송 없음, 내 IP 확인용
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def phone_url() -> str:
    return f"http://{lan_ip()}:{PORT}/?t={TOKEN}"


def post_dir(pid: str) -> Path:
    d = POSTS / secure_filename(pid)
    if not d.is_dir():
        abort(404)
    return d


def read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_post(d: Path) -> dict:
    req = read_json(d / "request.json", {})
    req["id"] = d.name
    req["draft"] = read_json(d / "draft.json")
    req["status_label"] = STATUS_LABEL.get(req.get("status"), req.get("status"))
    log = d / "save.log"
    req["log"] = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    notes = d / "notes.md"
    req["notes"] = notes.read_text(encoding="utf-8", errors="replace") if notes.exists() else ""
    return req


def media_list(d: Path) -> list[str]:
    exts = PHOTO_EXTS | VIDEO_EXTS
    return sorted(p.name for p in (d / "photos").iterdir() if p.suffix.lower() in exts)


def save_uploads(files, dest: Path, prefix: str = "") -> list[str]:
    names = []
    for f in files:
        if not f or not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in PHOTO_EXTS | VIDEO_EXTS:
            continue
        stem = re.sub(r"[^\w.-]+", "_", Path(f.filename).stem).strip("._")[:60]  # 한글 유지
        name = prefix + (stem or "file")
        target = dest / f"{name}{ext}"
        n = 1
        while target.exists():
            target = dest / f"{name}_{n}{ext}"
            n += 1
        f.save(target)
        names.append(target.name)
    return names


# ---------- 화면 ----------

@app.get("/")
def index():
    POSTS.mkdir(exist_ok=True)
    posts = [load_post(d) for d in sorted(POSTS.iterdir(), reverse=True) if d.is_dir()]
    return render_template("index.html", posts=posts, phone_url=phone_url())


@app.get("/qr.svg")
def qr_svg():
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(phone_url(), image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue(), 200, {"Content-Type": "image/svg+xml"}


@app.post("/new")
def new_post():
    pid = datetime.now().strftime("%Y%m%d-%H%M%S")
    d = POSTS / pid
    (d / "photos").mkdir(parents=True)
    photos = save_uploads(request.files.getlist("photos"), d / "photos")
    banner = save_uploads([request.files.get("banner")], d / "photos", prefix="_banner_")
    if not photos:
        shutil.rmtree(d)
        return "사진을 한 장 이상 올려주세요. <a href='/'>돌아가기</a>", 400
    write_json(d / "request.json", {
        "status": "requested",
        "created": datetime.now().isoformat(timespec="seconds"),
        "memo": request.form.get("memo", "").strip(),
        "place": request.form.get("place", "").strip(),
        "sponsored": bool(request.form.get("sponsored")),
        "no_cons": bool(request.form.get("no_cons")),      # 협찬 글: 아쉬운 점 빼기
        "auto": bool(request.form.get("auto")),            # 자동으로 글 쓰고 임시저장 (= 저장 승인)
        "banner": banner[0] if banner else None,
        "photos": photos,
        "feedback": [],
    })
    return redirect(url_for("post_page", pid=pid))


@app.get("/post/<pid>")
def post_page(pid):
    d = post_dir(pid)
    return render_template("post.html", p=load_post(d), media=media_list(d))


@app.get("/media/<pid>/<path:name>")
def media(pid, name):
    return send_from_directory(post_dir(pid) / "photos", name)


@app.post("/post/<pid>/edit")
def edit_draft(pid):
    """사이트에서 직접 고친 초안 저장. 최초 초안은 draft_original.json 으로 보관(스타일 학습용)."""
    d = post_dir(pid)
    draft = read_json(d / "draft.json")
    if not draft:
        abort(400)
    orig = d / "draft_original.json"
    if not orig.exists():
        write_json(orig, draft)
    draft["title"] = request.form.get("title", draft["title"]).strip()
    for i, b in enumerate(draft["blocks"]):
        key = f"block_{i}"
        if key in request.form and b["type"] in ("text", "bold", "quote"):
            b["text"] = request.form[key].replace("\r\n", "\n").strip()
    deleted = set(request.form.getlist("delete"))
    draft["blocks"] = [b for i, b in enumerate(draft["blocks"]) if str(i) not in deleted]
    draft["tags"] = [t.strip().lstrip("#") for t in request.form.get("tags", "").replace(",", " ").split() if t.strip()]
    write_json(d / "draft.json", draft)
    return redirect(url_for("post_page", pid=pid) + "#draft")


@app.post("/post/<pid>/feedback")
def feedback(pid):
    d = post_dir(pid)
    req = read_json(d / "request.json")
    text = request.form.get("feedback", "").strip()
    if text and req.get("status") not in ("writing", "saving"):
        req.setdefault("feedback", []).append({"at": datetime.now().isoformat(timespec="seconds"), "text": text, "done": False})
        req["status"] = "revise"
        req["auto"] = True  # 수정은 자동으로 (수정 후엔 초안까지만, 저장은 버튼으로)
        write_json(d / "request.json", req)
    return redirect(url_for("post_page", pid=pid))


@app.post("/post/<pid>/save")
def save(pid):
    d = post_dir(pid)
    dry = request.form.get("mode") == "test"
    if not (d / "draft.json").exists():
        return jsonify(ok=False, msg="아직 초안이 없어요."), 400
    if read_json(d / "request.json", {}).get("status") in ("writing", "saving", "requested", "revise"):
        return jsonify(ok=False, msg="지금 글을 쓰거나 저장하는 중이에요. 끝난 뒤 다시 눌러주세요."), 409
    if not save_lock.acquire(blocking=False):
        return jsonify(ok=False, msg="다른 글을 입력하는 중이에요. 끝난 뒤 다시 눌러주세요."), 409

    req = read_json(d / "request.json")
    req["status"] = "saving"
    write_json(d / "request.json", req)

    def run():
        try:
            ok = auto.run_save(d, dry)
            r = read_json(d / "request.json")
            r["status"] = ("tested" if dry else "saved") if ok else "failed"
            r["error"] = None if ok else "네이버 입력/저장 실패 · 로그 확인"
            if ok and not dry:
                r["saved_at"] = datetime.now().isoformat(timespec="seconds")
            write_json(d / "request.json", r)
        finally:
            save_lock.release()

    threading.Thread(target=run, daemon=True).start()
    return jsonify(ok=True)


@app.get("/post/<pid>/status")
def status(pid):
    p = load_post(post_dir(pid))
    return jsonify(status=p.get("status"), label=p["status_label"], log=p["log"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    POSTS.mkdir(exist_ok=True)
    print("=" * 60)
    print(f" PC에서 열기 : http://127.0.0.1:{PORT}/?t={TOKEN}")
    print(f" 폰에서 열기 : {phone_url()}  (같은 와이파이)")
    print("  (처음 실행 시 윈도우 방화벽 창이 뜨면 '개인 네트워크' 허용)")
    print("=" * 60)
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(phone_url())
        qr.print_ascii(invert=True)
    except Exception:
        pass
    if "--open" in sys.argv:
        import webbrowser

        threading.Timer(1.5, webbrowser.open, [f"http://127.0.0.1:{PORT}/?t={TOKEN}"]).start()
    threading.Thread(target=auto.worker, args=(save_lock,), daemon=True).start()
    print(" 자동 글쓰기 켜짐: 요청이 들어오면 초안 작성 → 네이버 임시저장 (발행은 안 함)")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
