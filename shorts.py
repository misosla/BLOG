"""블로그 사진·영상으로 세로 숏츠(1080x1920) 만들기 — 효과 + 목소리(내레이션).

  python shorts.py <shorts.json>

shorts.json (글 폴더 drafts/<글>/ 안에 둠):
{
  "draft": "draft.json",                  # 같은 폴더의 draft.json (사진 위치·모자이크 정보)
  "title": "서면 대형 카페\\n라숲 LASOOP",   # 화면 위쪽 고정 제목 (이모지 X)
  "voice": true,                          # 장면마다 say 를 읽어줌 (윈도우 한국어 음성, PC 안에서만 처리)
  "voice_rate": 1,                        # 말 빠르기 -10~10
  "scenes": [
    {"file": "a.jpg", "caption": "건물이 이게 뭐야", "say": "부산 서면에 이런 카페가 있다고?",
     "dur": 2.0, "motion": "punch", "trans": "flash"},
    {"file": "b.mp4", "caption": "곰돌이 트리", "start": 0, "dur": 3}
  ],
  "ending": "자세한 후기는\\n블로그 '깨알미소'에서!",
  "ending_say": "자세한 후기는 블로그에서 확인하세요!"
}
- motion: zoom_in / zoom_out / pan_left / pan_right / punch / none (안 쓰면 돌아가며 자동)
- trans : fade / slide_left / slide_up / whip / zoom / flash (안 쓰면 돌아가며 자동)
- 장면 길이는 dur 과 목소리 길이 중 긴 쪽
→ 같은 폴더에 shorts.mp4 (H.264, 30fps, AAC)

- 사진 얼굴은 draft.json 의 mosaic 그대로(없으면 자동 검출), 영상은 프레임마다 자동 검출해서 모자이크
- 원본 사진·영상은 건드리지 않음. 사진이 '다 쓴 사진'으로 옮겨졌어도 자동으로 찾아감
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import mosaic

W, H, FPS, SR = 1080, 1920, 30, 44100
TRANS_SEC = 0.35
PHOTO_TOP, PHOTO_H = 320, 1440   # 가운데 사진 영역
CAP_Y = PHOTO_TOP + PHOTO_H - 210
FONT = "C:/Windows/Fonts/malgunbd.ttf"
MOTIONS = ["zoom_in", "pan_right", "zoom_out", "pan_left"]
TRANSITIONS = ["slide_left", "zoom", "whip", "slide_up", "flash", "fade"]
PASTEL = [(255, 214, 226), (255, 238, 160), (198, 232, 255), (214, 244, 206), (234, 220, 255)]
ACCENT = (255, 105, 150)
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi"}


def _ease(t: float) -> float:
    return 1 - (1 - max(0.0, min(1.0, t))) ** 3


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT, size)


def _find(name: str, media_dir: Path) -> Path:
    """원래 폴더 → '다 쓴 사진/<날짜>/<폴더명>' 순서로 찾기."""
    p = Path(name)
    if p.is_absolute() and p.exists():
        return p
    if (media_dir / name).exists():
        return media_dir / name
    for c in sorted((media_dir.parent / "다 쓴 사진").glob(f"*/{media_dir.name}/{name}"), reverse=True):
        return c
    raise FileNotFoundError(f"사진/영상을 못 찾음: {name} (원래 폴더·'다 쓴 사진' 모두 없음)")


# ---------- 글씨 ----------
def _title_layer(title: str) -> Image.Image:
    ov = Image.new("RGBA", (W, PHOTO_TOP), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f, lh = _font(62), 80
    lines = title.split("\n")
    y = 175 - lh * len(lines) // 2
    for line in lines:
        w = d.textlength(line, font=f)
        d.text(((W - w) / 2, y), line, font=f, fill="white", stroke_width=5, stroke_fill="black")
        y += lh
    return ov


def _caption_layer(text: str, color: tuple) -> Image.Image | None:
    if not text:
        return None
    f, lh = _font(66), 88
    lines = text.split("\n")
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    tw = int(max(tmp.textlength(l, font=f) for l in lines))
    bw, bh = tw + 80, lh * len(lines) + 44
    im = Image.new("RGBA", (bw + 16, bh + 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((10, 12, bw + 10, bh + 12), 34, fill=(0, 0, 0, 90))       # 그림자
    d.rounded_rectangle((2, 2, bw, bh), 34, fill=color + (245,), outline=(255, 255, 255, 255), width=5)
    y = 22
    for line in lines:
        w = d.textlength(line, font=f)
        d.text(((bw - w) / 2, y), line, font=f, fill=(45, 30, 35))
        y += lh
    return im


def _paste_caption(canvas: Image.Image, cap: Image.Image | None, i: int) -> None:
    """자막 톡 튀어나오기 (0.3초)."""
    if cap is None:
        return
    t = min(1.0, i / 9)
    s = 0.55 + 0.45 * t + 0.14 * math.sin(math.pi * t)
    c = cap if abs(s - 1) < 1e-3 else cap.resize((max(1, int(cap.width * s)), max(1, int(cap.height * s))))
    if t < 1:
        a = c.getchannel("A").point(lambda v: int(v * min(1.0, t * 2.5)))
        c = c.copy(); c.putalpha(a)
    canvas.paste(c, ((W - c.width) // 2, CAP_Y - c.height // 2), c)


def _progress(canvas: Image.Image, frac: float) -> None:
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((60, 285, W - 60, 297), 6, fill=(255, 255, 255))
    d.rounded_rectangle((60, 285, 60 + int((W - 120) * frac), 297), 6, fill=ACCENT)


# ---------- 그림 ----------
def _background(img: Image.Image) -> Image.Image:
    s = max(W / img.width, H / img.height)
    bg = img.resize((int(img.width * s) + 1, int(img.height * s) + 1))
    l, t = (bg.width - W) // 2, (bg.height - H) // 2
    bg = bg.crop((l, t, l + W, t + H)).filter(ImageFilter.GaussianBlur(40))
    return Image.blend(bg, Image.new("RGB", (W, H)), 0.45)


def _window(fw: int, fh: int, motion: str, p: float) -> tuple[int, int, int, int]:
    cx = cy = 0.5
    if motion == "zoom_in":
        z = 1.0 + 0.13 * p
    elif motion == "zoom_out":
        z = 1.13 - 0.13 * p
    elif motion == "pan_right":
        z, cx = 1.18, 0.42 + 0.16 * p
    elif motion == "pan_left":
        z, cx = 1.18, 0.58 - 0.16 * p
    elif motion == "punch":   # 확 당겨졌다가 살짝 풀림
        z = 1.35 - 0.3 * _ease(p * 4) + 0.04 * p
    else:
        z = 1.0
    cw, ch = int(fw / z), int(fh / z)
    x0 = int(min(max(cx * fw - cw / 2, 0), fw - cw))
    y0 = int(min(max(cy * fh - ch / 2, 0), fh - ch))
    return x0, y0, cw, ch


def _frame(fg: np.ndarray, bg: Image.Image, motion: str, p: float) -> Image.Image:
    fh, fw = fg.shape[:2]
    s = min(W / fw, PHOTO_H / fh)
    tw, th = int(fw * s), int(fh * s)
    x0, y0, cw, ch = _window(fw, fh, motion, p)
    part = cv2.resize(fg[y0:y0 + ch, x0:x0 + cw], (tw, th), interpolation=cv2.INTER_AREA)
    canvas = bg.copy()
    canvas.paste(Image.fromarray(part), ((W - tw) // 2, PHOTO_TOP + (PHOTO_H - th) // 2))
    return canvas


def _photo_frames(path: Path, boxes, n: int, motion: str):
    img = mosaic._load(path)
    if boxes is None:
        bx = mosaic.detect(img)
    else:
        bx = [(int(x * img.width), int(y * img.height), int(w * img.width), int(h * img.height))
              for x, y, w, h, *_ in boxes]
    for b in bx:
        mosaic._pixelate(img, b)
    img.thumbnail((1700, 1700))
    bg, fg = _background(img), np.asarray(img)
    for i in range(n):
        yield _frame(fg, bg, motion, i / max(1, n - 1))


def _video_frames(path: Path, start: float, n: int):
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    t, frame, bg, last = start, None, None, None
    for i in range(n):
        want = start + i / FPS
        while t <= want:
            ok, f = cap.read()
            if not ok:
                break
            frame, t = f, t + 1 / src_fps
        if frame is not None:
            img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            for b in mosaic.detect(img):
                mosaic._pixelate(img, b)
            img.thumbnail((1600, 1600))
            bg = bg or _background(img)
            last = _frame(np.asarray(img), bg, "none", 0)
        if last is not None:
            yield last.copy()   # 영상이 짧으면 마지막 프레임 유지 (소리 싱크)
    cap.release()


def _transition(prev: np.ndarray, cur: np.ndarray, t: float, kind: str) -> np.ndarray:
    e = _ease(t)
    if kind in ("slide_left", "whip"):
        d = int(W * e)
        out = np.empty_like(cur)
        out[:, :W - d] = prev[:, d:]
        out[:, W - d:] = cur[:, :d]
        if kind == "whip" and 0.1 < t < 0.9:
            out = cv2.blur(out, (91, 1))
        return out
    if kind == "slide_up":
        d = int(H * e)
        out = np.empty_like(cur)
        out[:H - d] = prev[d:]
        out[H - d:] = cur[:d]
        return out
    if kind == "zoom":
        z = 1 + 0.35 * e
        cw, ch = int(W / z), int(H / z)
        x0, y0 = (W - cw) // 2, (H - ch) // 2
        big = cv2.resize(prev[y0:y0 + ch, x0:x0 + cw], (W, H))
        return cv2.addWeighted(big, 1 - e, cur, e, 0)
    if kind == "flash":
        white = np.full_like(cur, 255)
        if t < 0.5:
            return cv2.addWeighted(prev, 1 - t * 2, white, t * 2, 0)
        return cv2.addWeighted(white, 2 - t * 2, cur, t * 2 - 1, 0)
    return cv2.addWeighted(prev, 1 - e, cur, e, 0)


def _ending_frames(text: str, last: np.ndarray, n: int):
    bg = Image.fromarray(last).filter(ImageFilter.GaussianBlur(30))
    bg = Image.blend(bg, Image.new("RGB", (W, H)), 0.5)
    cap = _caption_layer(text, PASTEL[0])
    for i in range(n):
        c = bg.copy()
        if cap:
            t = min(1.0, i / 9)
            s = 0.55 + 0.45 * t + 0.14 * math.sin(math.pi * t)
            im = cap.resize((int(cap.width * s), int(cap.height * s)))
            c.paste(im, ((W - im.width) // 2, H // 2 - im.height // 2), im)
        yield np.asarray(c)


# ---------- 목소리 ----------
def _tts(lines: list[str], tmp: Path, rate: int) -> list[np.ndarray | None]:
    """윈도우 내장 한국어 음성(Heami)으로 읽기. 인터넷 안 씀."""
    jobs = [{"text": l, "out": str(tmp / f"v{i}.wav")} for i, l in enumerate(lines) if l]
    if not jobs:
        return [None] * len(lines)
    (tmp / "jobs.json").write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    ps = f"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -eq 'ko-KR' }} | Select-Object -First 1
if ($v) {{ $s.SelectVoice($v.VoiceInfo.Name) }}
$s.Rate = {int(rate)}
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({SR}, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($j in (Get-Content -Raw -Encoding UTF8 '{tmp / "jobs.json"}' | ConvertFrom-Json)) {{
  $s.SetOutputToWaveFile($j.out, $fmt); $s.Speak($j.text) }}
$s.SetOutputToNull()
"""
    (tmp / "tts.ps1").write_text(ps, encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp / "tts.ps1")],
                   check=True)
    out = []
    for i, l in enumerate(lines):
        p = tmp / f"v{i}.wav"
        if not l or not p.exists():
            out.append(None)
            continue
        with wave.open(str(p)) as w:
            a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        nz = np.nonzero(np.abs(a) > 300)[0]   # 앞뒤 무음 자르기
        out.append(a[max(0, nz[0] - 400): nz[-1] + 1200] if len(nz) else a)
    return out


def build(spec_path: Path) -> Path:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    d = json.loads((spec_path.parent / spec.get("draft", "draft.json")).read_text(encoding="utf-8"))
    media_dir = Path(d["media_dir"])
    marks = {Path(k).name: v for k, v in (d.get("mosaic") or {}).items()}
    out = spec_path.parent / spec.get("out", "shorts.mp4")
    scenes = spec["scenes"]
    tmp = Path(tempfile.mkdtemp(prefix="shorts_"))

    # 1) 목소리 → 장면 길이 확정
    use_voice = spec.get("voice", True)
    says = [sc.get("say", "") if use_voice else "" for sc in scenes]
    says.append(spec.get("ending_say", "") if use_voice else "")
    voices = _tts(says, tmp, spec.get("voice_rate", 1)) if any(says) else [None] * len(says)
    lens = []
    for sc, v in zip(scenes, voices):
        need = (len(v) / SR + 0.45) if v is not None else 0
        lens.append(int(max(float(sc.get("dur", 2.0)), need) * FPS))
    end_n = int(max(2.0, (len(voices[-1]) / SR + 0.6) if voices[-1] is not None else 0) * FPS) if spec.get("ending") else 0
    total = sum(lens) + end_n

    # 2) 소리 트랙
    audio = np.zeros(int(total / FPS * SR) + SR, dtype=np.float32)
    pos = 0
    for n, v in zip(lens + [end_n], voices):
        if v is not None:
            s = int((pos / FPS + 0.12) * SR)
            audio[s:s + len(v)] += v[: max(0, len(audio) - s)]
        pos += n
    peak = np.abs(audio).max()
    if peak > 0:
        audio *= 0.9 * 32767 / peak
    wav = tmp / "voice.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(audio.astype(np.int16).tobytes())

    # 3) 영상
    import imageio_ffmpeg
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", str(wav), "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    title = _title_layer(spec.get("title", ""))
    prev, done, tn = None, 0, int(TRANS_SEC * FPS)
    for k, (sc, n) in enumerate(zip(scenes, lens)):
        path = _find(sc["file"], media_dir)
        motion = sc.get("motion") or MOTIONS[k % len(MOTIONS)]
        kind = sc.get("trans") or TRANSITIONS[k % len(TRANSITIONS)]
        cap = _caption_layer(sc.get("caption", ""), PASTEL[k % len(PASTEL)])
        if path.suffix.lower() in VIDEO_EXT:
            frames = _video_frames(path, float(sc.get("start", 0)), n)
        else:
            frames = _photo_frames(path, marks.get(path.name), n, motion)
        print(f"  장면 {k + 1}/{len(scenes)}: {path.name} ({n / FPS:.1f}초, {motion}, {kind})", flush=True)
        last = prev
        for i, canvas in enumerate(frames):
            canvas.paste(title, (0, 0), title)
            _progress(canvas, (done + i) / total)
            _paste_caption(canvas, cap, i)
            f = np.asarray(canvas)
            if prev is not None and i < tn:
                f = _transition(prev, f, (i + 1) / (tn + 1), kind)
            proc.stdin.write(np.ascontiguousarray(f).tobytes())
            last = f
        done += n
        prev = last
    if end_n and prev is not None:
        for f in _ending_frames(spec["ending"], prev, end_n):
            proc.stdin.write(np.ascontiguousarray(f).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg 인코딩 실패")
    print(f"✔ 숏츠 완성: {out} ({total / FPS:.1f}초, 목소리 {'있음' if any(v is not None for v in voices) else '없음'})")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    build(Path(sys.argv[1]))
