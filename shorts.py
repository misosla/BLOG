"""블로그 사진·영상으로 세로 숏츠(1080x1920) 만들기 — 요즘 맛집 숏츠 스타일.

  python shorts.py <shorts.json>

스타일: 화면 꽉 찬 사진/영상 + 빠른 컷 + 컷마다 살짝 당겨지는 줌 + 색감 보정,
        자연스러운 AI 목소리(마이크로소프트 뉴럴 음성) + 말하는 단어에 맞춰 노랗게 바뀌는 자막,
        마지막에 깔끔한 정보 카드.

shorts.json (drafts/<글>/ 안에 둠):
{
  "draft": "draft.json",
  "voice": "ko-KR-SunHiNeural", "rate": "+15%", "pitch": "+0Hz",
  "place": "부산 서면 · 라숲",                  # 왼쪽 위 작은 위치 표시 (계속)
  "hook": "서면에 이런 *대형 카페*가?",          # 첫 장면 큰 제목. *별표* 안은 노란색
  "scenes": [
    {"files": ["a.jpg", "b.jpg"], "say": "말하는 문장 (자막도 이걸로)", "tag": "아보카도 말차 8,500원"},
    {"files": ["c.mp4@2.5"], "say": "..."}      # 영상은 파일명@시작초
  ],
  "outro": {"title": "라숲 LASOOP", "lines": ["📍 ...", "⏰ ..."], "say": "자세한 후기는 블로그에서!"}
}
- 장면 길이 = 목소리 길이. 장면 안 files 여러 개면 그 시간을 나눠서 빠르게 컷
- 사진 얼굴은 draft.json mosaic 그대로(없으면 자동 검출), 영상은 프레임마다 자동 모자이크
- 원본은 건드리지 않음. 사진이 '다 쓴 사진'으로 옮겨졌어도 자동으로 찾아감
- 목소리는 say 문장을 마이크로소프트 음성 서버로 보내서 만듦 (인터넷 필요)
- 내 목소리: "my_voice": "내녹음.m4a" → say 문장들(+outro say)을 순서대로, 문장 사이 1초씩 쉬면서 읽은
  녹음 파일 하나를 문장별로 잘라서 씀 (AI 음성 안 씀, 인터넷 X). 자막은 say 글자 그대로
"""
from __future__ import annotations

import asyncio
import json
import re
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
FONTS = Path(__file__).parent / "fonts"
YELLOW = (255, 224, 64)
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi"}
CAP_Y = int(H * 0.70)      # 자막 위치 (하단 UI 피해서)
PUNCH = 5                  # 컷 시작 때 당겨지는 프레임 수


def _ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _font(size: int, weight: str = "ExtraBold") -> ImageFont.FreeTypeFont:
    p = FONTS / f"Pretendard-{weight}.otf"
    return ImageFont.truetype(str(p if p.exists() else "C:/Windows/Fonts/malgunbd.ttf"), size)


def _find(name: str, media_dir: Path) -> Path:
    p = Path(name)
    if p.is_absolute() and p.exists():
        return p
    if (media_dir / name).exists():
        return media_dir / name
    for c in sorted((media_dir.parent / "다 쓴 사진").glob(f"*/{media_dir.name}/{name}"), reverse=True):
        return c
    raise FileNotFoundError(f"사진/영상을 못 찾음: {name}")


# ---------------- 목소리 ----------------
async def _tts_one(text: str, voice: str, rate: str, pitch: str, mp3: Path):
    import edge_tts
    c = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    words = []
    with open(mp3, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append((ch["offset"] / 1e7, (ch["offset"] + ch["duration"]) / 1e7, ch["text"]))
    return words


def _decode(mp3: Path) -> np.ndarray:
    raw = subprocess.run([_ffmpeg(), "-loglevel", "error", "-i", str(mp3), "-f", "s16le", "-ac", "1",
                          "-ar", str(SR), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32)


def _split_recording(path: Path, n: int) -> list[np.ndarray]:
    """내가 녹음한 파일 하나(문장 사이 잠깐씩 쉬기)를 n 문장으로 자르기: 가장 긴 쉼 n-1 곳에서 자름."""
    a = _decode(path)
    hop = SR // 50                                   # 20ms
    rms = np.sqrt(np.convolve(a ** 2, np.ones(hop) / hop, "same"))[::hop]
    loud = rms > max(rms.max() * 0.06, 200)
    idx = np.nonzero(loud)[0]
    if len(idx) == 0:
        raise ValueError(f"녹음에서 목소리를 못 찾음: {path}")
    gaps, run = [], None                              # (길이, 시작, 끝) 조용한 구간
    for i in range(idx[0], idx[-1] + 1):
        if not loud[i]:
            run = run if run is not None else i
        elif run is not None:
            gaps.append((i - run, run, i)); run = None
    cuts = sorted(sorted(gaps, reverse=True)[: n - 1], key=lambda g: g[1])
    if len(cuts) < n - 1:
        raise ValueError(f"녹음에서 문장 {n}개를 못 나눔 (쉼 {len(cuts) + 1}곳) — 문장 사이 1초씩 쉬고 다시 녹음")
    bounds = [idx[0]] + [c for g in cuts for c in (g[1], g[2])] + [idx[-1] + 1]
    pad = int(0.06 * SR)
    return [a[max(0, bounds[2 * k] * hop - pad): bounds[2 * k + 1] * hop + pad] for k in range(n)]


def _voice(texts: list[str], spec: dict, tmp: Path) -> list[tuple[np.ndarray, list] | None]:
    if spec.get("my_voice"):   # 내 목소리 녹음: say 있는 문장 순서대로 읽은 파일 하나
        rec = Path(spec["my_voice"])
        rec = rec if rec.is_absolute() else Path(spec["_dir"]) / rec
        want = [i for i, t in enumerate(texts) if t]
        parts = _split_recording(rec, len(want))
        out: list = [None] * len(texts)
        for i, p in zip(want, parts):
            out[i] = (p, [])          # 단어 시간은 글자 수 비율로 맞춤
        return out
    voice = spec.get("voice", "ko-KR-SunHiNeural")
    rate, pitch = spec.get("rate", "+15%"), spec.get("pitch", "+0Hz")

    async def run():
        out = []
        for i, t in enumerate(texts):
            if not t:
                out.append(None)
                continue
            mp3 = tmp / f"v{i}.mp3"
            words = await _tts_one(t, voice, rate, pitch, mp3)
            out.append((_decode(mp3), words))
        return out
    return asyncio.run(run())


def _token_times(say: str, words: list, total: float) -> list[tuple[str, float]]:
    """자막 낱말(띄어쓰기 단위)마다 시작 시간."""
    toks = say.split()
    if words and len(words) == len(toks):
        return [(t, w[0]) for t, w in zip(toks, words)]
    # 개수가 다르면 글자 수 비율로 나눔
    n = sum(len(t) for t in toks) or 1
    out, acc = [], 0.0
    start = words[0][0] if words else 0.05
    span = (words[-1][1] if words else total) - start
    for t in toks:
        out.append((t, start + span * acc / n))
        acc += len(t)
    return out


def _chunks(tt: list[tuple[str, float]], limit: int = 12) -> list[list[int]]:
    """한 줄 자막 묶음 (글자 수 limit 안쪽)."""
    groups, cur, n = [], [], 0
    for i, (t, _) in enumerate(tt):
        if cur and n + len(t) > limit:
            groups.append(cur)
            cur, n = [], 0
        cur.append(i)
        n += len(t)
    if cur:
        groups.append(cur)
    return groups


# ---------------- 글씨 ----------------
def _rich(text: str) -> list[tuple[str, tuple]]:
    """'*강조*' → 노란색 조각."""
    parts = re.split(r"(\*[^*]+\*)", text)
    return [(p.strip("*"), YELLOW if p.startswith("*") else (255, 255, 255)) for p in parts if p]


def _text_img(lines: list[list[tuple[str, tuple]]], size: int, weight="ExtraBold",
              stroke=7, line_gap=1.18) -> Image.Image:
    """여러 줄(줄마다 [(글자, 색)...]) → 그림자 있는 투명 글씨 이미지."""
    f = _font(size, weight)
    d0 = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    widths = [sum(d0.textlength(s, font=f) for s, _ in ln) for ln in lines]
    lh = int(size * line_gap)
    pad = stroke + 24
    w, h = int(max(widths)) + pad * 2, lh * len(lines) + pad * 2
    txt = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(txt)
    for k, ln in enumerate(lines):
        x = pad + (w - pad * 2 - widths[k]) / 2
        y = pad + k * lh
        for s, col in ln:
            d.text((x, y), s, font=f, fill=col, stroke_width=stroke, stroke_fill=(15, 15, 15))
            x += d.textlength(s, font=f)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow.putalpha(txt.getchannel("A").point(lambda v: int(v * 0.55)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.alpha_composite(shadow, (0, 6))
    out.alpha_composite(txt)
    return out


def _pill(text: str, size: int, bg: tuple, fg: tuple, weight="Bold") -> Image.Image:
    f = _font(size, weight)
    tw = ImageDraw.Draw(Image.new("RGB", (1, 1))).textlength(text, font=f)
    w, h = int(tw) + size * 2, int(size * 1.9)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, h - 1), h // 2, fill=bg)
    d.text((size, (h - size * 1.25) / 2), text, font=f, fill=fg)
    return im


def _scaled(im: Image.Image, s: float) -> Image.Image:
    return im if abs(s - 1) < 1e-3 else im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))))


# ---------------- 그림 ----------------
_LUT = None


def _grade(arr: np.ndarray) -> np.ndarray:
    """요즘 숏츠 색감: 대비·채도 살짝 올리고 따뜻하게 + 비네팅."""
    global _LUT
    if _LUT is None:
        x = np.arange(256, dtype=np.float32) / 255
        s = x + 0.12 * (x - 0.5) * (1 - np.abs(2 * x - 1))          # S커브
        _LUT = [np.clip(255 * (s * g), 0, 255).astype(np.uint8) for g in (1.03, 1.0, 0.95)]  # R G B
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
        _LUT.append((1 - 0.28 * np.clip(r - 0.55, 0, 1) ** 1.5)[..., None].astype(np.float32))
    out = np.dstack([cv2.LUT(arr[..., c], _LUT[c]) for c in range(3)])
    hsv = cv2.cvtColor(out, cv2.COLOR_RGB2HSV)
    hsv[..., 1] = cv2.convertScaleAbs(hsv[..., 1], alpha=1.12)
    out = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)
    return (out.astype(np.float32) * _LUT[3]).astype(np.uint8)


def _cover(src: np.ndarray, z: float, cx: float, cy: float) -> np.ndarray:
    """9:16 꽉 차게 자르기 (z 배 확대, 중심 cx·cy 비율)."""
    sh, sw = src.shape[:2]
    if sw / sh > W / H:
        ch = sh / z; cw = ch * W / H
    else:
        cw = sw / z; ch = cw * H / W
    x0 = min(max(cx * sw - cw / 2, 0), sw - cw)
    y0 = min(max(cy * sh - ch / 2, 0), sh - ch)
    crop = src[int(y0):int(y0 + ch), int(x0):int(x0 + cw)]
    return cv2.resize(crop, (W, H), interpolation=cv2.INTER_LINEAR)


def _load_photo(path: Path, boxes) -> np.ndarray:
    img = mosaic._load(path)
    if boxes is None:
        bx = mosaic.detect(img)
    else:
        bx = [(int(x * img.width), int(y * img.height), int(w * img.width), int(h * img.height))
              for x, y, w, h, *_ in boxes]
    for b in bx:
        mosaic._pixelate(img, b)
    s = min(1.0, 2600 / max(img.size))
    if s < 1:
        img = img.resize((int(img.width * s), int(img.height * s)), Image.LANCZOS)
    return np.asarray(img)


MOVES = [(1.00, 1.08, 0.5, 0.5), (1.10, 1.03, 0.5, 0.5), (1.08, 1.08, 0.45, 0.55), (1.08, 1.08, 0.55, 0.45)]


def _shot_frames(path: Path, n: int, k: int, boxes, vstart: float):
    """한 컷의 프레임들 (RGB np)."""
    if path.suffix.lower() in VIDEO_EXT:
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        cap.set(cv2.CAP_PROP_POS_MSEC, vstart * 1000)
        t, frame, last = vstart, None, None
        for i in range(n):
            while t <= vstart + i / FPS:
                ok, f = cap.read()
                if not ok:
                    break
                frame, t = f, t + 1 / fps
            if frame is not None:
                img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                for b in mosaic.detect(img):
                    mosaic._pixelate(img, b)
                z = 1.0 + 0.06 * max(0, 1 - i / PUNCH)
                last = _grade(_cover(np.asarray(img), z, 0.5, 0.5))
            if last is not None:
                yield last
        cap.release()
        return
    src = _load_photo(path, boxes)
    z0, z1, ca, cb = MOVES[k % len(MOVES)]
    for i in range(n):
        p = i / max(1, n - 1)
        punch = 0.07 * (1 - min(1, i / PUNCH)) ** 2
        z = z0 + (z1 - z0) * p + punch
        cx = ca + (cb - ca) * p
        yield _grade(_cover(src, z, cx, 0.5))


def build(spec_path: Path) -> Path:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    d = json.loads((spec_path.parent / spec.get("draft", "draft.json")).read_text(encoding="utf-8"))
    media_dir = Path(d["media_dir"])
    marks = {Path(k).name: v for k, v in (d.get("mosaic") or {}).items()}
    out = spec_path.parent / spec.get("out", "shorts.mp4")
    scenes, outro = spec["scenes"], spec.get("outro") or {}
    spec["_dir"] = str(spec_path.parent)
    tmp = Path(tempfile.mkdtemp(prefix="shorts_"))

    # 1) 목소리
    print("목소리 만드는 중...", flush=True)
    voices = _voice([sc.get("say", "") for sc in scenes] + [outro.get("say", "")], spec, tmp)
    lens = []
    for sc, v in zip(scenes, voices):
        sec = len(v[0]) / SR + 0.08 if v else float(sc.get("dur", 1.6))
        lens.append(max(int(sec * FPS), 12 * len(sc["files"])))
    out_n = int(max(2.6, (len(voices[-1][0]) / SR + 0.5) if voices[-1] else 0) * FPS) if outro else 0
    total = sum(lens) + out_n

    audio = np.zeros(int(total / FPS * SR) + SR, dtype=np.float32)
    pos = 0
    for n, v in zip(lens + [out_n], voices):
        if v:
            s = int(pos / FPS * SR)
            audio[s:s + len(v[0])] += v[0][: len(audio) - s]
        pos += n
    if np.abs(audio).max() > 0:
        audio *= 0.92 * 32767 / np.abs(audio).max()
    wav = tmp / "voice.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(audio.astype(np.int16).tobytes())

    # 2) 영상
    cmd = [_ffmpeg(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", str(wav), "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    chip = _pill(spec["place"], 34, (0, 0, 0, 120), (255, 255, 255)) if spec.get("place") else None
    hook = _text_img([_rich(l) for l in spec["hook"].split("\n")], 96, "Black", stroke=9) if spec.get("hook") else None
    last = None
    shot_no = 0
    for k, (sc, n, v) in enumerate(zip(scenes, lens, voices)):
        say = sc.get("say", "")
        tt = _token_times(say, v[1] if v else [], n / FPS) if say else []
        groups = _chunks(tt)
        cap_cache: dict = {}
        tag = _pill(sc["tag"], 44, YELLOW + (255,), (20, 20, 20), "ExtraBold") if sc.get("tag") else None
        files = sc["files"]
        per = [n // len(files) + (1 if j < n % len(files) else 0) for j in range(len(files))]
        print(f"  장면 {k + 1}/{len(scenes)} ({n / FPS:.1f}초): {', '.join(files)}", flush=True)
        i = 0
        for j, fname in enumerate(files):
            name, _, vs = fname.partition("@")
            path = _find(name, media_dir)
            for fi, f in enumerate(_shot_frames(path, per[j], shot_no, marks.get(path.name), float(vs or 0))):
                canvas = Image.fromarray(f).convert("RGBA")
                t = i / FPS
                if chip:
                    canvas.alpha_composite(chip, (48, 150))
                if hook is not None and k == 0:
                    s = 1.0 + 0.25 * max(0, 1 - i / 6) ** 2
                    hk = _scaled(hook, s)
                    canvas.alpha_composite(hk, ((W - hk.width) // 2, 430 - hk.height // 2))
                if tag is not None:
                    e = min(1, i / 7)
                    x = int(-tag.width + (48 + tag.width) * (1 - (1 - e) ** 3))
                    canvas.alpha_composite(tag, (x, CAP_Y - 200))
                if groups:
                    cur = max((q for q, (_, st) in enumerate(tt) if st <= t), default=-1)
                    gi = next((g for g, grp in enumerate(groups) if cur in grp), 0)
                    key = (gi, cur)
                    if key not in cap_cache:
                        seg = []
                        for q in groups[gi]:
                            seg.append((tt[q][0] + " ", YELLOW if q == cur else (255, 255, 255)))
                        cap_cache[key] = _text_img([seg], 78)
                    cimg = cap_cache[key]
                    gstart = tt[groups[gi][0]][1]
                    s = 1.0 + 0.08 * max(0, 1 - (t - gstart) * FPS / 4) if t >= gstart else 1.0
                    cimg = _scaled(cimg, s)
                    canvas.alpha_composite(cimg, ((W - cimg.width) // 2, CAP_Y - cimg.height // 2))
                frame = np.asarray(canvas.convert("RGB"))
                proc.stdin.write(frame.tobytes())
                last = frame
                i += 1
            shot_no += 1
        while i < n and last is not None:   # 영상이 짧아 모자라면 마지막 프레임으로 채움
            proc.stdin.write(last.tobytes()); i += 1

    # 3) 정보 카드
    if out_n and last is not None:
        bg = Image.fromarray(last).filter(ImageFilter.GaussianBlur(28))
        bg = Image.blend(bg, Image.new("RGB", (W, H)), 0.55).convert("RGBA")
        card = Image.new("RGBA", (W - 140, 760), (0, 0, 0, 0))
        dc = ImageDraw.Draw(card)
        dc.rounded_rectangle((0, 0, card.width - 1, card.height - 1), 48, fill=(255, 255, 255, 235))
        dc.text((70, 66), outro.get("title", ""), font=_font(80, "Black"), fill=(20, 20, 20))
        dc.rounded_rectangle((70, 175, 190, 185), 5, fill=YELLOW)
        y = 230
        for line in outro.get("lines", []):
            dc.text((70, y), line, font=_font(48, "Bold"), fill=(50, 50, 50))
            y += 82
        foot = _pill("자세한 후기는 블로그 '깨알미소'", 42, (20, 20, 20, 255), (255, 255, 255))
        for i in range(out_n):
            e = 1 - (1 - min(1, i / 8)) ** 3
            c = bg.copy()
            c.alpha_composite(card, (70, int(H / 2 - 430 + 80 * (1 - e))))
            if i > 10:
                c.alpha_composite(foot, ((W - foot.width) // 2, H // 2 + 400))
            f = np.asarray(c.convert("RGB"))
            if i < 6:   # 부드럽게 넘어가기
                f = cv2.addWeighted(last, 1 - i / 6, f, i / 6, 0)
            proc.stdin.write(np.ascontiguousarray(f).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg 인코딩 실패")
    print(f"✔ 숏츠 완성: {out} ({total / FPS:.1f}초)")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    build(Path(sys.argv[1]))
