"""자동 모드: 사이트 요청 → 사진 준비 → 클로드코드가 초안 작성 → 검사 → 네이버 임시저장.

web.py 가 켜져 있는 동안 백그라운드에서 한 번에 한 건씩 처리.
발행은 절대 하지 않는다 (blog.py save 는 임시저장까지만).
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).parent
POSTS = ROOT / "posts"
DAILY_AUTO_SAVE_LIMIT = 3          # 하루 자동 임시저장 최대 (대량 업로드 방지)
WRITE_TIMEOUT = 25 * 60            # 초안 작성 최대 25분
SAVE_TIMEOUT = 20 * 60


def read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def set_status(d: Path, status: str, **extra) -> None:
    r = read_json(d / "request.json", {})
    r["status"] = status
    r.update(extra)
    write_json(d / "request.json", r)


def claude_bin() -> str | None:
    """클로드코드 실행 파일: .env CLAUDE_BIN → PATH → VSCode 확장 안의 것(최신 버전)."""
    if os.getenv("CLAUDE_BIN") and Path(os.environ["CLAUDE_BIN"]).exists():
        return os.environ["CLAUDE_BIN"]
    found = shutil.which("claude")
    if found:
        return found
    pattern = str(Path.home() / ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude.exe")
    cands = sorted(glob.glob(pattern), key=os.path.getmtime)
    return cands[-1] if cands else None


def saved_today() -> int:
    today = date.today().isoformat()
    n = 0
    for d in POSTS.iterdir() if POSTS.exists() else []:
        r = read_json(d / "request.json", {}) if d.is_dir() else {}
        if r.get("auto_saved") and str(r.get("saved_at", "")).startswith(today):
            n += 1
    return n


WRITE_PROMPT = """[자동 모드] 블로그 비서 사이트 요청 posts/{pid} 의 초안을 써줘. CLAUDE.md 의 '자동 모드' 절차를 그대로 따라.
- 요청 내용: posts/{pid}/request.json
- 사진 준비 자료: posts/{pid}/_work/prep.json (번호 모아보기 sheet*.jpg / 얼굴 후보 faces/*.jpg / 가운데 centers.jpg)
- 결과물: posts/{pid}/draft.json (media_dir = "{media}") 과 posts/{pid}/notes.md
- 지금은 사용자에게 질문할 수 없어. 메모·사진으로 확인 안 되는 내용은 쓰지 말고 【】 빈칸도 남기지 마.
- 네이버 입력/저장은 하지 마 (사이트가 검사 후 함). 셸 명령도 쓰지 마.
- 다 끝나면 마지막 줄에 DRAFT_OK 또는 DRAFT_FAIL: 이유 를 써.
"""

REVISE_PROMPT = """[자동 모드 - 수정] posts/{pid}/request.json 의 feedback 중 done:false 인 요청대로 posts/{pid}/draft.json 을 고쳐줘.
CLAUDE.md '자동 모드' 규칙을 따르고, 고친 요청은 done:true 로 바꿔. 셸 명령 쓰지 마. 네이버 저장은 하지 마.
다 끝나면 마지막 줄에 DRAFT_OK 또는 DRAFT_FAIL: 이유 를 써.
"""


def run_claude(prompt: str, log: Path) -> tuple[bool, str]:
    exe = claude_bin()
    if not exe:
        return False, "클로드코드 실행 파일을 못 찾음 (.env 에 CLAUDE_BIN 설정 필요)"
    cmd = [exe, "-p", prompt, "--permission-mode", "acceptEdits",
           "--allowedTools", "Read,Write,Edit,Glob,Grep",
           "--disallowedTools", "Bash,PowerShell,WebFetch,WebSearch,Agent",
           "--output-format", "text"]
    try:
        with open(log, "w", encoding="utf-8") as f:
            p = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=WRITE_TIMEOUT,
                               encoding="utf-8", errors="replace")
            f.write(p.stdout)
    except subprocess.TimeoutExpired:
        return False, "초안 작성 시간 초과"
    lines = [ln.strip() for ln in p.stdout.strip().splitlines() if ln.strip()]
    last = lines[-1] if lines else ""
    if p.returncode != 0:
        return False, f"클로드코드 오류 (코드 {p.returncode})"
    if "DRAFT_OK" not in last:
        return False, last[:200] or "결과 없음"
    return True, ""


def check_draft(d: Path) -> str | None:
    """저장 전 검사. 문제 있으면 이유 문자열."""
    sys.path.insert(0, str(ROOT))
    from draft import Draft

    p = d / "draft.json"
    if not p.exists():
        return "draft.json 이 없음"
    try:
        draft = Draft.load(p)
    except Exception as e:
        return f"초안 형식 오류: {e}"
    if "【" in draft.title or any("【" in b.get("text", "") for b in draft.blocks):
        return "채우지 않은 【】 빈칸이 있음"
    if Path(draft.media_dir).resolve() != (d / "photos").resolve():
        return "media_dir 이 요청 사진 폴더가 아님"
    return None


def run_save(d: Path, dry: bool) -> bool:
    cmd = [sys.executable, str(ROOT / "blog.py"), "save", str(d / "draft.json"), "--keep-photos"]
    if dry:
        cmd.append("--dry-run")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "BLOG_NO_WAIT": "1"}
    with open(d / "save.log", "w", encoding="utf-8") as log:
        try:
            code = subprocess.call(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, env=env, timeout=SAVE_TIMEOUT)
        except subprocess.TimeoutExpired:
            log.write("\n✘ 시간 초과\n")
            code = 1
    return code == 0


def process(d: Path, lock) -> None:
    """요청 한 건 처리 (lock = 네이버 입력 동시 실행 방지용, web.py 와 공유)."""
    r = read_json(d / "request.json", {})
    pid = d.name
    status = r.get("status")

    if status == "requested":
        set_status(d, "writing", writing_kind="requested", auto_started=datetime.now().isoformat(timespec="seconds"))
        sys.path.insert(0, str(ROOT))
        import prep

        try:
            prep.prepare(d / "photos", d / "_work")
        except Exception as e:
            set_status(d, "failed", error=f"사진 준비 실패: {e}")
            return
        ok, why = run_claude(WRITE_PROMPT.format(pid=pid, media=str((d / "photos").resolve()).replace("\\", "\\\\")),
                             d / "write.log")
    elif status == "revise":
        set_status(d, "writing", writing_kind="revise")
        ok, why = run_claude(REVISE_PROMPT.format(pid=pid), d / "write.log")
    else:
        return

    problem = why if not ok else check_draft(d)
    if problem:
        set_status(d, "failed", error=problem)
        return
    draft = read_json(d / "draft.json")
    orig = d / "draft_original.json"
    if status == "requested" and not orig.exists():
        write_json(orig, draft)  # 스타일 학습용 최초본

    # 수정 요청이거나, 자동 저장을 끈 요청이거나, 하루 한도를 넘으면 → 초안까지만
    if status == "revise" or not r.get("auto", False):
        set_status(d, "drafted", error=None)
        return
    if saved_today() >= DAILY_AUTO_SAVE_LIMIT:
        set_status(d, "drafted", error=f"오늘 자동 저장 {DAILY_AUTO_SAVE_LIMIT}편 한도 → 확인 후 [임시저장]을 눌러주세요")
        return

    with lock:
        set_status(d, "saving")
        ok = run_save(d, dry=False)
    if ok:
        set_status(d, "saved", error=None, auto_saved=True, saved_at=datetime.now().isoformat(timespec="seconds"))
    else:
        set_status(d, "failed", error="네이버 입력/저장 실패 · 로그 확인")


def worker(lock, interval: int = 10) -> None:
    """요청 폴더를 주기적으로 확인해 오래된 것부터 한 건씩 처리."""
    # 꺼지기 전에 처리 중이던 건 다시 처리 대상으로
    for d in sorted(POSTS.glob("*")) if POSTS.exists() else []:
        r = read_json(d / "request.json", {}) if d.is_dir() else {}
        if r.get("status") == "writing":
            set_status(d, r.get("writing_kind", "requested"))
        elif r.get("status") == "saving":  # 저장 도중 꺼졌으면 결과를 알 수 없음 → 사용자 확인
            set_status(d, "failed", error="저장 도중 프로그램이 꺼짐 · 네이버 '저장 글'에서 확인해 주세요")
    while True:
        try:
            for d in sorted(POSTS.glob("*")):
                r = read_json(d / "request.json", {}) if d.is_dir() else {}
                if r.get("status") in ("requested", "revise") and r.get("auto"):
                    process(d, lock)
                    break
        except Exception as e:  # 작업기는 죽지 않게
            print(f"[자동] 오류: {e}", flush=True)
        time.sleep(interval)
