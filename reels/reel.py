#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["librosa==1.1.0", "opencv-python-headless>=4.10,<5", "pillow>=11", "numpy>=2"]
# ///
"""Raw drift footage + a song -> a finished vertical reel.

  reel.py analyze PROJECT              find the action and the beat, draw contact sheets
  reel.py plan PROJECT --hook "..."    write plan.json, the edit as an editable list
  reel.py render PROJECT [--draft]     render plan.json, then check the result

PROJECT is a folder holding footage/ (video clips) and, optionally, music/ (one song).
"""
import argparse, json, math, os, re, subprocess, sys
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
BRAND = json.loads((HERE / "brand.json").read_text())
W, H, FPS, SR = 1080, 1920, 30, 48000
VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".ts"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
WORKERS = max(1, min(6, os.cpu_count() or 1))


def run(cmd, **kw):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, **kw)
    if r.returncode:
        sys.exit(f"{cmd[0]} failed:\n{r.stderr.decode(errors='replace')[-1500:]}")
    return r


def rgb(name):
    h = BRAND[name].lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def smooth(x):
    x = np.clip(x, 0, 1)
    return x * x * (3 - 2 * x)


def ease_out(x):
    return 1 - (1 - np.clip(x, 0, 1)) ** 4


# ---------- reading media ----------

def probe(path):
    d = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]).stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v:
        return None
    w, h = v["width"], v["height"]
    rot = next((abs(int(s["rotation"])) for s in v.get("side_data_list", []) if "rotation" in s), 0)
    if rot % 180 == 90:
        w, h = h, w
    n, q = map(int, v.get("avg_frame_rate", "30/1").split("/"))
    fps = n / q if n and q else 30.0
    return {"w": w, "h": h, "fps": min(fps, 120.0), "dur": float(v.get("duration") or d["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in d["streams"]),
            "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"),
            "matrix": v.get("color_space", "unknown")}


def to_rgb(info, w, h):
    """Filter from the clip's own colour to plain 8-bit BT.709 RGB at w x h."""
    if info["hdr"]:  # iPhone HDR looks washed out unless it is tone-mapped
        return (f"zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
                f"zscale=t=bt709:m=bt709:r=tv,format=yuv420p,scale={w}:{h}:flags=bicubic:in_color_matrix=bt709,format=rgb24")
    m = ":in_color_matrix=bt709" if info["matrix"] in ("unknown", "unspecified") and info["h"] >= 700 else ""
    return f"scale={w}:{h}:flags=bicubic{m},format=rgb24"


class Frames:
    """Sequential decoder with a short memory. Ask for frame numbers in rising order."""

    def __init__(self, path, info, start, w, h, fps):
        self.w, self.h, self.n, self.buf = w, h, -1, deque(maxlen=12)
        self.p = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-ss", f"{max(0, start):.4f}", "-i", str(path), "-an", "-sn",
             "-vf", f"fps={fps:.5f}," + to_rgb(info, w, h), "-f", "rawvideo", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=w * h * 3)

    def get(self, i):
        i = max(i, 0)
        while self.n < i:
            raw = self.p.stdout.read(self.w * self.h * 3)
            if len(raw) < self.w * self.h * 3:
                break  # past the end: hold the last frame
            self.buf.append(np.frombuffer(raw, np.uint8).reshape(self.h, self.w, 3))
            self.n += 1
        if not self.buf:
            raise RuntimeError("no frames could be read here")
        return self.buf[max(-len(self.buf), min(-1, i - self.n - 1))]

    def close(self):
        self.p.stdout.close()
        self.p.kill()
        self.p.wait()


def read_audio(path, sr=SR, ch=2, start=0, dur=None):
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.4f}", "-i", path]
    if dur:
        cmd += ["-t", f"{dur:.4f}"]
    r = run(cmd + ["-vn", "-ac", ch, "-ar", sr, "-f", "f32le", "-"])
    return np.frombuffer(r.stdout, np.float32).reshape(-1, ch).copy()


# ---------- analyze ----------

AFPS, AW = 12, 256


def analyze_clip(path):
    info = probe(path)
    if not info or info["dur"] < 1:
        return None
    ah = max(2, round(AW * info["h"] / info["w"] / 2) * 2)
    fr = Frames(path, info, 0, AW, ah, AFPS)
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST)
    prev = None
    motion, yaw, luma, cuts, focus, diffs = [], [], [], [0.0], [], []
    xs = np.arange(AW)
    i = 0
    while True:
        f = fr.get(i)
        if fr.n < i:
            break
        g = cv2.cvtColor(f, cv2.COLOR_RGB2GRAY)
        luma.append(float(g.mean()) / 255)
        if prev is None:
            motion.append(0); yaw.append(0); focus.append(np.nan); diffs.append(0)
        else:
            diffs.append(float(cv2.absdiff(g, prev).mean()))
            recent = np.median(diffs[-9:-1]) if len(diffs) > 4 else 8
            if diffs[-1] > 24 and diffs[-1] > 3.5 * recent + 6 and i / AFPS - cuts[-1] > 0.4:
                cuts.append(i / AFPS)  # the raw clip itself cuts here
                motion.append(motion[-1]); yaw.append(yaw[-1]); focus.append(np.nan)
            else:
                fl = dis.calc(prev, g, None)
                bg = np.median(fl.reshape(-1, 2), axis=0)
                rest = np.hypot(*(fl - bg).transpose(2, 0, 1))
                motion.append(float(np.hypot(fl[..., 0], fl[..., 1]).mean()))
                yaw.append(float(abs(bg[0])))
                # Locked-off camera: whatever moves is the subject. Chase cam: it is centred.
                col = np.where(rest > 1.0, rest, 0).sum(0)
                focus.append(float((col * xs).sum() / col.sum() / AW)
                             if np.hypot(*bg) < 0.25 and col.sum() > 30 else np.nan)
        prev = g
        i += 1
    fr.close()
    n = len(motion)
    loud = np.zeros(n)
    if info["audio"]:
        a = read_audio(path, 16000, 1)[:, 0]
        hop = 16000 // AFPS
        for k in range(n):
            s = a[k * hop:(k + 1) * hop]
            loud[k] = math.sqrt(float((s ** 2).mean())) if len(s) else 0
    cuts.append(info["dur"])
    return {"file": Path(path).name, **info, "motion": motion, "yaw": yaw, "loud": loud.tolist(),
            "luma": luma, "cuts": cuts, "focus": focus}


def subject(f):
    """Where to aim the crop at the start and end of a moment: a line through what moved."""
    x = np.flatnonzero(~np.isnan(f))
    if len(x) < 4:
        return [0.5, 0.5]
    k, c = np.polyfit(x, f[x], 1)
    return [round(float(np.clip(c + k * i, 0.05, 0.95)), 3) for i in (0, len(f) - 1)]


def find_moments(clips):
    """Score every instant against the whole shoot, then keep separate peaks."""
    def norm(key):
        allv = np.concatenate([np.asarray(c[key]) for c in clips])
        lo, hi = np.percentile(allv, [10, 97])
        return [np.clip((np.asarray(c[key]) - lo) / (hi - lo + 1e-9), 0, 1) if hi - lo > 1e-4
                else np.zeros(len(c[key])) for c in clips]
    out = []
    k = np.hanning(AFPS + 2)[1:-1]
    k /= k.sum()
    for ci, (c, m, y, l) in enumerate(zip(clips, norm("motion"), norm("yaw"), norm("loud"))):
        s = np.convolve(0.4 * m + 0.3 * y + 0.3 * l, k, "same")
        lum = np.asarray(c["luma"])
        s[(lum < 0.04) | (np.asarray(c["motion"]) < 0.05)] = 0  # black or frozen
        for a, b in zip(c["cuts"], c["cuts"][1:]):
            if b - a < 0.8:
                continue
            seg = s[int(a * AFPS):int(b * AFPS)].copy()
            t = np.arange(len(seg)) / AFPS + a
            seg[(t < a + 0.3) | (t > b - 0.3)] = 0
            while len(seg) and seg.max() > 0.12:
                p = int(seg.argmax())
                fo = np.asarray(c["focus"])
                q = int(t[p] * AFPS)
                out.append({"clip": ci, "at": round(float(t[p]), 3), "score": round(float(seg[p]), 3),
                            "lo": round(a, 3), "hi": round(b, 3),
                            "focus": subject(fo[max(0, q - 7):q + 8])})
                seg[abs(t - t[p]) < 1.4] = 0
    out.sort(key=lambda m: -m["score"])
    return out


def find_beats(path):
    import librosa
    y = read_audio(path, 22050, 1)[:, 0]
    hop = 256
    env = librosa.onset.onset_strength(y=y, sr=22050, hop_length=hop, aggregate=np.median)
    _, bf = librosa.beat.beat_track(onset_envelope=env, sr=22050, hop_length=hop)
    fr = 22050 / hop
    if len(bf) < 8:
        sys.exit("Could not find a beat in this song.")
    # Most tracks are on a grid. Fit one, then slide it onto the attacks.
    bt = bf / fr
    period = float(np.median(np.diff(bt)))
    for _ in range(4):
        idx = np.round((bt - bt[len(bt) // 2]) / period)
        period, off = np.polyfit(idx, bt, 1)
    err = float(np.median(abs(bt - (idx * period + off))))
    steady = err < 0.035
    if steady:
        T = np.arange(len(env))
        best = (-1, 0, period)
        ks = np.arange(-4000, 4000)
        for dp in np.linspace(-0.004, 0.004, 33):
            p = period * (1 + dp)
            for do in np.linspace(-0.06, 0.06, 25):
                g = ks * p + off + do
                g = g[(g > 0) & (g < len(y) / 22050 - .1)]
                v = float(np.interp(g * fr, T, env).mean())
                if v > best[0]:
                    best = (v, do, p)
        _, do, period = best
        g = ks * period + off + do
        # onset strength peaks slightly after the attack; land cuts on the attack
        beats = g[(g >= 0) & (g < len(y) / 22050)] - 0.012
    else:
        beats = bt
    # bar line = the beat of four with the most low end; drop = biggest lasting jump in energy
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    low = S[1:14].sum(0)
    lowon = np.maximum(0, np.diff(low, prepend=low[:1]))
    at = lambda e, t: float(e[max(0, int(t * fr) - 2):int(t * fr) + 6].max(initial=0))
    phase = int(np.argmax([np.mean([at(lowon, t) for t in beats[p::4]]) for p in range(4)]))
    power = S.sum(0) + 3 * low
    bars = beats[phase::4]
    e = np.array([power[int(a * fr):int(b * fr)].mean() for a, b in zip(bars, bars[1:])])
    e /= e.max() + 1e-9
    jump = [e[i:i + 4].mean() - e[max(0, i - 2):i].mean() + 0.3 * e[i:i + 4].mean() if 2 <= i <= len(e) - 4 else -1
            for i in range(len(e))]
    drop = int(np.argmax(jump)) if len(e) >= 6 else 0
    return {"file": Path(path).name, "dur": len(y) / 22050, "bpm": round(60 / period, 2), "steady": steady,
            "beats": [round(float(b), 4) for b in beats], "drop_beat": phase + 4 * drop}


def sheets(proj, clips, moments):
    """One picture per clip: a row per moment, with the vertical crop drawn on."""
    out = proj / "work" / "sheets"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.jpg"):
        old.unlink()
    font = ImageFont.truetype(str(HERE / "fonts/BarlowCondensed-SemiBold.ttf"), 22)
    for ci, c in enumerate(clips):
        ms = [(i, m) for i, m in enumerate(moments) if m["clip"] == ci][:8]
        if not ms:
            continue
        cw = 300
        ch = round(cw * c["h"] / c["w"])
        im = Image.new("RGB", (cw * 5, (ch + 28) * len(ms)))
        d = ImageDraw.Draw(im)
        for r, (i, m) in enumerate(ms):
            y = r * (ch + 28)
            d.text((6, y + 1), f"moment {i}   {c['file']}   at {m['at']}s   score {m['score']}", font=font, fill="white")
            for k, dt in enumerate((-0.8, -0.4, 0, 0.4, 0.8)):
                t = min(max(m["at"] + dt, 0), c["dur"] - 0.15)
                fr = Frames(proj / "footage" / c["file"], c, t, cw, ch, 30)
                im.paste(Image.fromarray(fr.get(0)), (k * cw, y + 28))
                fr.close()
                bw = min(cw, ch * 9 / 16)
                x = k * cw + (cw - bw) * np.clip((np.interp(dt, [-.5, .5], m["focus"]) - bw / cw / 2) / max(1e-6, 1 - bw / cw), 0, 1)
                d.rectangle([x, y + 28, x + bw, y + 27 + ch], outline=rgb("cyan"), width=2)
        im.save(out / f"{ci:02d}_{Path(c['file']).stem}.jpg", quality=85)


def analyze(proj):
    files = sorted(p for p in (proj / "footage").glob("*") if p.suffix.lower() in VIDEO)
    if not files:
        sys.exit(f"No video files in {proj / 'footage'}")
    with ProcessPoolExecutor(WORKERS) as ex:
        clips = [c for c in ex.map(analyze_clip, map(str, files)) if c]
    if not clips:
        sys.exit("None of the clips could be used (each needs at least one second of video).")
    moments = find_moments(clips)
    songs = sorted(p for p in (proj / "music").glob("*") if p.suffix.lower() in AUDIO | VIDEO) if (proj / "music").is_dir() else []
    music = find_beats(songs[0]) if songs else None
    for c in clips:  # exposure, so clips shot differently sit together
        c["level"] = round(float(np.median([l for l in c["luma"] if l > .04] or [.4])), 3)
        for k in ("motion", "yaw", "loud", "luma", "focus"):
            del c[k]
    (proj / "work").mkdir(exist_ok=True)
    (proj / "work/analysis.json").write_text(json.dumps({"clips": clips, "moments": moments, "music": music}, indent=1))
    sheets(proj, clips, moments)
    for c in clips:
        print(f"{c['file']}: {c['w']}x{c['h']} {c['fps']:.0f}fps {c['dur']:.1f}s{' HDR' if c['hdr'] else ''}")
    print(f"{len(moments)} moments found; contact sheets in {proj / 'work/sheets'}")
    if music:
        print(f"song: {music['bpm']} bpm, drop at {music['beats'][music['drop_beat']]:.2f}s"
              + ("" if music["steady"] else "  (tempo drifts; following each beat)"))
    else:
        print("no song: cutting to a 140 bpm grid with engine sound only")


# ---------- plan ----------

# (beats, preset, extras). The drop sits right after the build.
INTRO = [(4, "hit", {}), (2, "steady", {"enter": "whip"}), (2, "steady", {}), (2, "rush", {"enter": "whip"}),
         (2, "steady", {}), (1, "steady", {}), (1, "steady", {}), (1, "steady", {}), (1, "rush", {})]
DROP = [(4, "hit", {"flash": True, "shake": True, "hero": True}), (2, "steady", {"enter": "whip"}), (2, "hit", {}),
        (1, "steady", {}), (1, "steady", {}), (2, "hit", {"shake": True}), (2, "rush", {"enter": "whip"}), (2, "steady", {}),
        (4, "slow", {})]


def plan(proj, seconds, hook):
    A = json.loads((proj / "work/analysis.json").read_text())
    mu, moments = A["music"], A["moments"]
    if not moments:
        sys.exit("No usable action found in the footage.")
    beat = 60 / mu["bpm"] if mu else 60 / 140
    step = 2 if beat < 0.33 else 1  # very fast songs: count in half time
    beat *= step
    end = 4
    intro, drop = list(INTRO), list(DROP)
    want = max(3, len(moments))
    total = lambda: (sum(b for b, *_ in intro + drop) + end) * beat
    # Fit the length asked for and the footage there is, a bar at a time.
    while total() > seconds + 2 * beat or len(intro) + len(drop) > want:
        if len(intro) > 5 and len(intro) >= len(drop):
            intro = intro[:-4] if len(intro) == 9 else intro[:-2]
        elif len(drop) > 1:
            drop = drop[:-1]
        elif len(intro) > 1:
            intro = intro[:-1]
        else:
            break
    while total() < seconds - 4 * beat and len(intro) + len(drop) + 5 <= want:
        drop[-1:-1] = [(2, "steady", {}), (2, "rush", {"enter": "whip"}), (2, "hit", {}), (1, "steady", {}), (1, "steady", {})]
    pad = -sum(b for b, *_ in intro) % 4
    if pad:  # keep the drop on a bar line
        b, p, x = intro[-1]
        intro[-1] = (b + pad, p, x)
    slots = intro + drop
    # Best moment on the drop, next best opens, then whatever is strongest without repeating a clip back to back.
    pool = list(range(len(moments)))
    picks = [None] * len(slots)
    first = [i for i in (len(intro), 0, len(slots) - 1) if i < len(slots)]
    for s in dict.fromkeys(first + list(range(len(slots)))):
        near = {moments[picks[j]]["clip"] for j in (s - 1, s + 1) if 0 <= j < len(slots) and picks[j] is not None}
        choice = next((m for m in pool if moments[m]["clip"] not in near), pool[0] if pool else None)
        if choice is None:
            choice = s % len(moments)
        else:
            pool.remove(choice)
        picks[s] = choice
    shots = []
    for (b, preset, extra), m in zip(slots, picks):
        mo = moments[m]
        shots.append({"clip": A["clips"][mo["clip"]]["file"], "at": mo["at"], "beats": b, "speed": preset,
                      "focus": mo["focus"], "fit": "fill", "zoom": 1.0, "moment": m, **extra})
    intro_beats = sum(b for b, *_ in intro)
    first_beat = max(0, mu["drop_beat"] - intro_beats * step) if mu else 0
    if mu and first_beat + (sum(b for b, *_ in slots) + end) * step >= len(mu["beats"]):
        first_beat = max(0, len(mu["beats"]) - (sum(b for b, *_ in slots) + end) * step - 1)
    P = {"music": {"file": mu["file"], "first_beat": first_beat, "beat_step": step} if mu else None,
         "titles": [{"text": hook, "from_beat": 0, "beats": 4, "y": 330}] if hook else [],
         "shots": shots, "end_card": {"beats": end, "tagline": BRAND["tagline"]}}
    (proj / "plan.json").write_text(json.dumps(P, indent=1))
    n = sum(s["beats"] for s in shots) + end
    print(f"{proj / 'plan.json'}: {len(shots)} shots, about {n * beat:.1f}s, drop after {intro_beats} beats")
    if len(set(picks)) < len(picks):
        print("warning: not enough footage, so some moments repeat")
    if n * beat < seconds - 4 * beat:
        print("note: shorter than asked, because there are only so many distinct moments")


# ---------- timing ----------

def speed_keys(shot, T, beat):
    s = shot["speed"]
    if isinstance(s, list):  # [[beat, speed], ...]
        return [(b * beat, v) for b, v in s], shot.get("hit_beat", 0) * beat
    if isinstance(s, (int, float)):
        return [(0, s)], T / 2
    if s == "hit":  # rush in, land the moment in slow motion on a beat, drive out
        h = beat * (1 if T > 1.5 * beat else 0.5)
        return [(0, 2.6), (h - 0.10, 2.2), (h + 0.04, 0.42), (T - 0.22, 0.5), (T, 1.5)], h
    if s == "rush":
        return [(0, 0.9), (T, 2.4)], T / 2
    if s == "slow":
        return [(0, 0.5)], T / 2
    return [(0, 1.0)], T / 2


def source_time(shot, T, beat, lo, hi, rate, fps):
    """Source seconds for each output instant, at `rate` samples a second."""
    keys, hit = speed_keys(shot, T, beat)
    t = np.arange(int(round(T * rate)) + 1) / rate
    v = np.full_like(t, keys[0][1])
    for (a, va), (b, vb) in zip(keys, keys[1:]):
        k = (t >= a)
        v[k] = va + (vb - va) * smooth((t[k] - a) / max(b - a, 1e-6))
    if fps < 48:  # 30 fps footage has no spare frames for deep slow motion
        v = np.maximum(v, 0.65)
    S = np.concatenate([[0], np.cumsum((v[1:] + v[:-1]) / 2 / rate)])
    room = hi - lo - 0.06
    if S[-1] > room > 0:
        S *= room / S[-1]
    s = shot["at"] + S - np.interp(hit, t, S)
    return s + max(0, lo + 0.02 - s[0]) - max(0, s[-1] - (hi - 0.04))


def timeline(proj):
    P = json.loads((proj / "plan.json").read_text())
    A = json.loads((proj / "work/analysis.json").read_text())
    clips = {c["file"]: c for c in A["clips"]}
    total = sum(s["beats"] for s in P["shots"]) + P["end_card"]["beats"]
    if P["music"]:
        step = P["music"]["beat_step"]
        b = np.asarray(A["music"]["beats"])[P["music"]["first_beat"]::step]
        if len(b) <= total:
            gap = float(np.median(np.diff(b)))
            b = np.concatenate([b, b[-1] + gap * np.arange(1, total + 2 - len(b))])
        start = max(0.0, float(b[0]))
        grid = b[:total + 1] - start
    else:
        start, grid = 0.0, np.arange(total + 1) * 60 / 140
    grid[0] = 0
    grid = np.round(grid * FPS) / FPS
    at = lambda x: float(np.interp(x, np.arange(len(grid)), grid))
    shots, pos = [], 0
    for i, s in enumerate(P["shots"]):
        if s["clip"] not in clips:
            sys.exit(f"shot {i}: no such clip {s['clip']}")
        c = clips[s["clip"]]
        a, b = at(pos), at(pos + s["beats"])
        lo, hi = next(((x, y) for x, y in zip(c["cuts"], c["cuts"][1:]) if x <= s["at"] < y), (0, c["dur"]))
        shots.append({**s, "f0": round(a * FPS), "f1": round(b * FPS), "lo": lo, "hi": hi,
                      "beat": (b - a) / s["beats"], "info": c})
        pos += s["beats"]
    return P, shots, {"start": start, "at": at, "f_end": shots[-1]["f1"], "frames": round(grid[-1] * FPS)}


# ---------- picture ----------

def grade_tables():
    g = BRAND["grade"]
    x = np.linspace(0, 1, 256)
    s = x + g["contrast"] * (smooth(x) - x)
    tint = lambda n: np.array(rgb(n)) / 255 - np.mean(rgb(n)) / 255
    k = g["split_tone"]
    lut = np.stack([s + k * tint("cyan")[c] * (1 - x) ** 2 * smooth(x * 6) + k * 0.6 * tint("red")[c] * x ** 2 * (1 - x) * 4
                    for c in range(3)], 1)
    lut = np.clip(lut, 0, 1)
    sat, lum = g["saturation"], np.array([.2126, .7152, .0722])
    M = np.eye(3) * sat + (1 - sat) * lum[None, :]
    yy, xx = np.mgrid[-1:1:H * 1j, -1:1:W * 1j]
    vig = 1 - g["vignette"] * smooth((np.hypot(xx * .8, yy) - 0.55) / 0.85)
    rng = np.random.default_rng(7)
    grain = cv2.resize(rng.normal(0, g["grain"], (H * 2 // 3 + 64, W * 2 // 3 + 64)).astype(np.float32), None, fx=1.5, fy=1.5)
    return lut, M.astype(np.float32), vig.astype(np.float32)[..., None], grain


def grade(img, T, level, n):
    lut, M, vig, grain = T
    gamma = np.clip(math.log(0.38) / math.log(np.clip(level, .05, .9)), 0.72, 1.3)  # pull clips together
    x = (np.linspace(0, 1, 256) ** gamma * 255).astype(int)
    img = cv2.transform(img, M)
    img = cv2.LUT(img, (lut[x] * 255).astype(np.uint8)[None])
    oy, ox = (n * 37) % 60, (n * 53) % 60
    out = img.astype(np.float32) * vig + grain[oy:oy + H, ox:ox + W, None]
    return np.clip(out, 0, 255).astype(np.uint8)


def between(a, b, t):
    """An in-between frame that follows the motion, for smooth slow motion."""
    s = 384 / a.shape[1]
    ga, gb = (cv2.cvtColor(cv2.resize(f, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY) for f in (a, b))
    if np.abs(ga.astype(int) - gb).mean() < 0.3:
        return a
    # Check the motion both ways, and plain-blend wherever it can't be trusted.
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    fl, back = dis.calc(ga, gb, None), dis.calc(gb, ga, None)
    yy, xx = np.mgrid[0:ga.shape[0], 0:ga.shape[1]].astype(np.float32)
    miss = np.linalg.norm(fl + cv2.remap(back, xx + fl[..., 0], yy + fl[..., 1], cv2.INTER_LINEAR, borderValue=99), axis=2)
    bad = cv2.dilate((miss > 1.2).astype(np.float32), np.ones((7, 7)))
    bad = cv2.resize(cv2.GaussianBlur(bad, (0, 0), 3), (a.shape[1], a.shape[0]))[..., None]
    fl = cv2.resize(cv2.GaussianBlur(fl, (0, 0), 1.5), (a.shape[1], a.shape[0])) / s
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]].astype(np.float32)
    wa = cv2.remap(a, xx - t * fl[..., 0], yy - t * fl[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    wb = cv2.remap(b, xx + (1 - t) * fl[..., 0], yy + (1 - t) * fl[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    good = cv2.addWeighted(wa, 1 - t, wb, t, 0)
    if bad.max() < 0.02:
        return good
    return (good * (1 - bad) + cv2.addWeighted(a, 1 - t, b, t, 0) * bad).astype(np.uint8)


def shot_frames(proj, s, T, fa, fb):
    """Yield finished picture frames fa..fb (absolute) of one shot."""
    c, n = s["info"], s["f1"] - s["f0"]
    src = source_time(s, n / FPS, s["beat"], s["lo"], s["hi"], FPS, c["fps"])
    sfps = min(max(c["fps"], 24), 60)
    sh = min(H, c["h"]) // 2 * 2
    sw = round(c["w"] * sh / c["h"] / 2) * 2
    i0 = fa - s["f0"]
    start = max(0, src[i0] - 2 / sfps)
    fr = Frames(proj / "footage" / s["clip"], c, start, sw, sh, sfps)
    keys, hit = speed_keys(s, n / FPS, s["beat"])
    rng = np.random.default_rng(s["f0"])
    jit = rng.normal(0, 1, (n + 1, 2))
    for i in range(i0, fb - s["f0"]):
        t = i / FPS
        p = (src[i] - start) * sfps
        span = (src[i + 1] - src[i]) * sfps
        k = int(math.floor(p + 1e-3))
        if span < 0.95:
            frac = p - k
            f = fr.get(k)
            if 0.08 < frac < 0.92:
                f = between(f, fr.get(k + 1), float(frac))
            elif frac >= 0.92:
                f = fr.get(k + 1)
        else:  # fast: a real shutter would smear these frames together
            m = max(1, round(span * 0.6))
            f = fr.get(k)
            if m > 1:
                f = np.mean([f] + [fr.get(k + j) for j in range(1, min(m, 8))], axis=0, dtype=np.float32).astype(np.uint8)
        zoom = s["zoom"] * (1.02 + 0.035 * i / n)
        zoom *= 1 + 0.055 * math.exp(-t / 0.09)  # small punch on every cut
        dx = dy = 0.0
        after = t - hit
        if s["speed"] == "hit" and after >= 0:
            zoom *= 1 + 0.07 * math.exp(-after / 0.14)
        if s.get("shake") and 0 <= after < 0.5:
            amp = 20 * math.exp(-after / 0.13)
            dx, dy = jit[i] * amp
            zoom *= 1.025
        whip = 0.0
        if s.get("enter") == "whip" and t < 0.17:
            whip = (1 - ease_out(t / 0.17)) * 620
        fx = s["focus"][0] + (s["focus"][1] - s["focus"][0]) * smooth(i / max(1, n - 1))
        if s.get("fit") == "wide":  # whole width, over a blurred copy of itself
            scale = W / sw * zoom
            bg = cv2.resize(cv2.GaussianBlur(cv2.resize(f, (96, 54)), (0, 0), 3), (round(H * sw / sh), H))
            x0 = (bg.shape[1] - W) // 2
            bg = (bg[:, max(0, x0):max(0, x0) + W] * 0.4).astype(np.uint8)
            if bg.shape[1] < W:
                bg = cv2.resize(bg, (W, H))
            fx = 0.5
        else:
            scale = max(W / sw, H / sh) * zoom
            bg = None
        half = W / 2 / scale / sw
        cx = np.clip(fx, half, 1 - half) * sw if half < 0.5 else sw / 2
        M = np.array([[scale, 0, W / 2 - cx * scale + dx + whip], [0, scale, H / 2 - sh / 2 * scale + dy]], np.float32)
        out = cv2.warpAffine(f, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT if bg is not None else cv2.BORDER_REFLECT)
        if bg is not None:
            top = max(0, int(M[1, 2]) + 1); bot = min(H, int(M[1, 2] + sh * scale) - 1)
            bg[top:bot] = out[top:bot]
            out = bg
        elif scale > 1.5:  # cropped HD is enlarged: win back some bite
            out = cv2.addWeighted(out, 1.45, cv2.GaussianBlur(out, (0, 0), 2.2), -0.45, 0)
        if whip > 40:
            out = cv2.blur(out, (int(whip / 3) | 1, 1))
        if (s.get("shake") and 0 <= after < 0.1) or (s.get("flash") and t < 0.1):
            e = 10
            out = np.dstack([np.roll(out[..., 0], e, 1), out[..., 1], np.roll(out[..., 2], -e, 1)])
        out = grade(out, T, c["level"], s["f0"] + i)
        if s.get("flash") and i < 4:
            out = cv2.addWeighted(out, 1, np.full_like(out, 255), (0.85, 0.5, 0.25, 0.1)[i], 0)
        yield out
    fr.close()


# ---------- titles ----------

def font(size, bold=True):
    return ImageFont.truetype(str(HERE / "fonts" / ("BarlowCondensed-BlackItalic.ttf" if bold else "BarlowCondensed-SemiBold.ttf")), size)


SLANT = 0.21  # matches the italic angle


def text_line(line, size):
    """One line as RGBA. *word* gets the red block."""
    parts = [(p.strip("*"), p.startswith("*")) for p in re.findall(r"\*[^*]+\*|[^*]+", line) if p.strip()]
    f = font(size)
    asc, h = int(size * .74), int(size * .98)
    space = size * .2
    widths = [f.getlength(t.strip().upper()) + (size * .26 if m else 0) for t, m in parts]
    im = Image.new("RGBA", (int(sum(widths) + space * (len(parts) - 1) + size * .5), h + 30), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    x = size * .14
    for (t, m), w in zip(parts, widths):
        base = asc + size * .11
        if m:
            top, bot = base - size * .80, base + size * .10
            k = SLANT * (bot - top)
            d.polygon([(x + k, top), (x + w + k * .6, top), (x + w - k * .4, bot), (x, bot)], fill=(*rgb("red"), 255))
        d.text((x + (size * .13 if m else 0), base), t.strip().upper(), font=f, fill=(*rgb("white"), 255), anchor="ls")
        x += w + space
    return im


def fit_lines(text, width, biggest):
    lines = [l.strip() for l in text.split("|") if l.strip()]
    if len(lines) == 1 and len(lines[0].split()) > 2 and "*" not in lines[0]:
        w = lines[0].split()
        k = min(range(1, len(w)), key=lambda j: abs(len(" ".join(w[:j])) - len(" ".join(w[j:]))))
        lines = [" ".join(w[:k]), " ".join(w[k:])]
    size = biggest
    while size > 60 and max(text_line(l, size).width for l in lines) > width:
        size -= 6
    return [text_line(l, size) for l in lines], size


def paste(img, layer, x, y, reveal=1.0, alpha=1.0):
    """Composite RGBA with a slanted left-to-right reveal."""
    h, w = layer.shape[:2]
    a = layer[..., 3].astype(np.float32) / 255 * alpha
    if reveal < 1:
        yy, xx = np.mgrid[0:h, 0:w]
        a = a * (xx + yy * SLANT < reveal * (w + h * SLANT))
    x, y = int(round(x)), int(round(y))
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x0 >= x1 or y0 >= y1:
        return
    sl = np.s_[y0 - y:y1 - y, x0 - x:x1 - x]
    A = a[sl][..., None]
    img[y0:y1, x0:x1] = (img[y0:y1, x0:x1] * (1 - A) + layer[sl][..., :3] * A).astype(np.uint8)


class Titles:
    def __init__(self, P, tl):
        self.items = []
        for t in P["titles"]:
            lines, size = fit_lines(t["text"], 940, 230)
            self.items.append({"a": tl["at"](t["from_beat"]), "b": tl["at"](t["from_beat"] + t["beats"]), "y": t.get("y", 330),
                               "size": size, "lines": [np.array(l) for l in lines]})
        for it in self.items:  # soft shadow so white text survives smoke and sky
            it["shadow"] = []
            for l in it["lines"]:
                p = cv2.copyMakeBorder(l[..., 3], 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=0)
                s = np.zeros((*p.shape, 4), np.uint8)
                s[..., 3] = cv2.GaussianBlur(p, (0, 0), 14)
                it["shadow"].append(s)

    def draw(self, img, n):
        t = n / FPS
        for it in self.items:
            if not it["a"] <= t < it["b"]:
                continue
            for k, (l, sh) in enumerate(zip(it["lines"], it["shadow"])):
                u = (t - it["a"] - k * 0.07 + 1 / FPS) / 0.24
                if u <= 0:
                    continue
                out = np.clip((t - it["b"] + 0.14 + k * .02) / 0.14, 0, 1) ** 2
                x = 62 - 130 * (1 - ease_out(u)) + 900 * out
                y = it["y"] + k * it["size"] * .92
                paste(img, sh, x - 40, y - 34, alpha=.6 * float(ease_out(u)) * (1 - out))
                paste(img, l, x, y, reveal=float(ease_out(u)), alpha=1 - out)


def end_card(P, still, n, frames):
    """League name built big over the last shot, wiped in with the two brand stripes."""
    t = n / FPS
    bg = (cv2.GaussianBlur(cv2.warpAffine(still, cv2.getRotationMatrix2D((W / 2, H / 2), 0, 1.08 + .04 * n / frames), (W, H)),
                           (0, 0), 24) * 0.26).astype(np.uint8)
    bg = cv2.addWeighted(bg, 1, np.full_like(bg, rgb("black")), .6, 0)
    img = still.copy()
    u = float(smooth((t + 1 / FPS) / 0.5)) * (W + H * SLANT + 560)
    edge = lambda off: np.array([[-9000, 0], [u - off, 0], [u - off - H * SLANT, H], [-9000, H]], np.int32)
    cv2.fillPoly(img, [edge(0)], rgb("cyan"), cv2.LINE_AA)
    cv2.fillPoly(img, [edge(130)], rgb("red"), cv2.LINE_AA)
    m = np.zeros((H, W), np.uint8)
    cv2.fillPoly(m, [edge(480)], 255, cv2.LINE_AA)
    a = m[..., None].astype(np.float32) / 255
    img = (img * (1 - a) + bg * a).astype(np.uint8)
    y = 560
    for k, word in enumerate(BRAND["name"]):
        size = 420
        while text_line(word, size).width > 960:
            size -= 6
        size = min(size, 330)
        l = np.array(text_line(f"*{word}*" if k == 1 else word, size if k != 1 else int(size * .97)))
        v = (t - 0.3 - k * 0.08) / 0.28
        if v > 0:
            paste(img, l, 56 - 160 * (1 - float(ease_out(v))), y, reveal=float(ease_out(v)))
        y += int(size * .86)
    line = "   ".join(x for x in (P["end_card"].get("tagline"), BRAND["handle"]) if x)
    v = (t - 0.65) / 0.3
    if line and v > 0:
        size = 66
        while font(size, False).getlength(line) > 930:
            size -= 2
        im = Image.new("RGBA", (W, 110), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((0, 74), line, font=font(size, False), fill=(*rgb("white"), 255), anchor="ls")
        paste(img, np.array(im), 84, y + 40, alpha=float(ease_out(v)))
    return img


# ---------- render ----------

def encoder(path, args):
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709",
         "-color_trc", "bt709", *args, str(path)], stdin=subprocess.PIPE)


def render_chunk(job):
    cv2.setNumThreads(1)
    proj, k, fa, fb, path = job
    P, shots, tl = timeline(proj)
    T, titles = grade_tables(), Titles(P, tl)
    enc = encoder(path, ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "4"])
    for s in shots:
        a, b = max(fa, s["f0"]), min(fb, s["f1"])
        if a >= b:
            continue
        for n, img in enumerate(shot_frames(proj, s, T, a, b), a):
            titles.draw(img, n)
            enc.stdin.write(img.tobytes())
    if fb > tl["f_end"]:
        last = shots[-1]
        *_, still = shot_frames(proj, last, T, last["f1"] - 1, last["f1"])
        for n in range(max(fa, tl["f_end"]), fb):
            enc.stdin.write(end_card(P, still, n - tl["f_end"], tl["frames"] - tl["f_end"]).tobytes())
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("encoding failed")


def fx_sounds():
    rng = np.random.default_rng(3)
    t = np.arange(int(.42 * SR)) / SR
    noise = np.convolve(rng.normal(0, 1, len(t)), np.ones(9) / 9, "same")
    whoosh = noise * np.sin(np.pi * np.clip(t / .42, 0, 1)) ** 3 * .5
    t = np.arange(int(1.1 * SR)) / SR
    f = 38 + 70 * np.exp(-t / .06)
    boom = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / .3)
    boom[:2400] += rng.normal(0, .35, 2400) * np.exp(-np.arange(2400) / 500)
    return whoosh, boom


def soundtrack(proj, P, shots, tl, with_music):
    n = round(tl["frames"] / FPS * SR)
    mix, engine, fx = np.zeros((n, 2)), np.zeros((n, 2)), np.zeros((n, 2))
    lvl = BRAND["mix"]
    whoosh, boom = fx_sounds()

    def add(snd, at, g):
        a = int(at * SR)
        s = snd[max(0, -a):]
        a = max(0, a)
        s = s[:max(0, n - a)]
        fx[a:a + len(s)] += (s * g)[:, None]
    for s in shots:
        T = (s["f1"] - s["f0"]) / FPS
        a = round(s["f0"] / FPS * SR)
        t0 = s["f0"] / FPS
        _, hit = speed_keys(s, T, s["beat"])
        if s.get("enter") == "whip":
            add(whoosh, t0 - .2, .5)
        if s.get("flash"):
            add(boom, t0, .8)
        if s.get("shake"):
            add(boom, t0 + hit, .9)
        if not s["info"]["audio"]:
            continue
        src = source_time(s, T, s["beat"], s["lo"], s["hi"], SR, s["info"]["fps"])[:-1]
        raw = read_audio(proj / "footage" / s["clip"], SR, 2, max(0, src[0] - .05), src[-1] - src[0] + .15)
        if not len(raw):
            continue
        q = (src - max(0, src[0] - .05)) * SR  # pitch follows speed, like tape
        seg = np.stack([np.interp(q, np.arange(len(raw)), raw[:, c]) for c in (0, 1)], 1)
        seg *= min(6, .16 / (math.sqrt(float((seg ** 2).mean())) + 1e-5))
        r = np.minimum(1, np.minimum(np.arange(len(seg)), np.arange(len(seg))[::-1]) / 480)  # 10 ms fades, no clicks
        seg = (seg * r[:, None])[:n - a]
        engine[a:a + len(seg)] += seg
    music = np.zeros((n, 2))
    if with_music and P["music"]:
        m = read_audio(proj / "music" / P["music"]["file"], SR, 2, tl["start"], n / SR)[:n]
        m = m * .2 / (math.sqrt(float((m ** 2).mean())) + 1e-5)
        music[:len(m)] = m
        k = int(.02 * SR)
        music[:k] *= np.linspace(0, 1, k)[:, None]
    else:
        lvl = {**lvl, "engine": 1.0}
    mix = music * lvl["music"] + engine * lvl["engine"] + fx * lvl["effects"] * .5
    k = min(n, int(.7 * SR))
    mix[-k:] *= (np.linspace(1, 0, k) ** 1.5)[:, None]
    mix = np.tanh(mix * 1.15)  # catch peaks softly
    out = proj / "work" / ("mix.wav" if with_music else "nomusic.wav")
    raw = out.with_suffix(".f32")
    raw.write_bytes(mix.astype(np.float32).tobytes())
    src = ["-f", "f32le", "-ar", SR, "-ac", 2, "-i", raw]
    r = run(["ffmpeg", "-hide_banner", *src, "-af", "loudnorm=print_format=json", "-f", "null", "-"]).stderr.decode()
    m = json.loads(r[r.rindex("{"):r.rindex("}") + 1])
    if m["input_i"] == "-inf":
        run(["ffmpeg", "-v", "error", "-y", *src, out])
    else:
        # Reach -14 with plain gain, then catch the peaks at 4x rate so none hide between samples.
        gain = -14 - float(m["input_i"])
        for _ in range(3):
            run(["ffmpeg", "-v", "error", "-y", *src, "-af", f"volume={gain:.2f}dB,aresample={SR * 4},"
                 f"alimiter=limit=0.70:level=false:attack=3:release=60,aresample={SR}", "-c:a", "pcm_s16le", out])
            e = run(["ffmpeg", "-hide_banner", "-i", out, "-af", "ebur128", "-f", "null", "-"]).stderr.decode()
            off = -14 - float(re.findall(r"I:\s+(-?[\d.]+) LUFS", e)[-1])
            if abs(off) < 0.4:
                break
            gain += off
    raw.unlink()
    return out


def render(proj, draft):
    P, shots, tl = timeline(proj)
    work, outd = proj / "work", proj / "output"
    outd.mkdir(exist_ok=True)
    for f in work.glob("chunk_*.mp4"):
        f.unlink()
    n = tl["frames"]
    # Break at cuts, so no two workers decode the same shot for nothing.
    edges = [s["f0"] for s in shots] + [tl["f_end"], n]
    jobs = [(proj, i, a, b, work / f"chunk_{i:03d}.mp4") for i, (a, b) in enumerate(zip(edges, edges[1:])) if b > a]
    with ProcessPoolExecutor(WORKERS) as ex:
        list(ex.map(render_chunk, sorted(jobs, key=lambda j: j[2] - j[3])))
    (work / "chunks.txt").write_text("".join(f"file '{j[4].name}'\n" for j in jobs))
    q = ["-preset", "veryfast", "-crf", "24"] if draft else ["-preset", "slow", "-crf", "17", "-maxrate", "18M", "-bufsize", "30M"]
    name = "draft" if draft else "reel"
    outs = []
    a1 = soundtrack(proj, P, shots, tl, True)
    main = outd / f"{name}.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-i", work / "chunks.txt", "-i", a1, "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", *q, "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", FPS * 2, "-c:a", "aac", "-b:a", "256k",
         "-movflags", "+faststart", main])
    outs.append(main)
    if P["music"] and not draft:  # for adding the song inside Instagram instead
        a2 = soundtrack(proj, P, shots, tl, False)
        alt = outd / "reel-no-music.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-i", main, "-i", a2, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
             "-b:a", "256k", "-movflags", "+faststart", alt])
        outs.append(alt)
    for j in jobs:
        j[4].unlink()
    for o in outs:
        print(o)
    if P["music"]:
        print(f"song starts at {tl['start']:.2f}s")
    check(proj, main, shots, tl)


def check(proj, path, shots, tl):
    bad = []
    d = json.loads(run(["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-of", "json", path]).stdout)["streams"]
    v = next(s for s in d if s["codec_type"] == "video")
    if (v["width"], v["height"]) != (W, H):
        bad.append(f"size is {v['width']}x{v['height']}")
    if int(v["nb_read_packets"]) != tl["frames"]:
        bad.append(f"{v['nb_read_packets']} frames, expected {tl['frames']}")
    if not any(s["codec_type"] == "audio" for s in d):
        bad.append("no sound")
    log = run(["ffmpeg", "-hide_banner", "-i", path, "-vf", "blackdetect=d=0.15:pix_th=0.06,freezedetect=n=0.0008:d=0.3",
               "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr.decode()
    end = tl["f_end"] / FPS
    for kind, t in re.findall(r"(black_start:|freeze_start: )([\d.]+)", log):
        if float(t) < end - .05:
            bad.append(f"{'black' if 'black' in kind else 'frozen'} picture at {t}s")
    loud = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", log)[-1])
    peak = float(re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", log)[-1])
    if not -15.5 < loud < -12.5:
        bad.append(f"loudness {loud} LUFS, wanted -14")
    if peak > -0.5:
        bad.append(f"peak {peak} dBFS")
    # A sheet of every shot: just after the cut, the middle, just before the next.
    pick = [f for s in shots for f in (s["f0"] + 1, (s["f0"] + s["f1"]) // 2, s["f1"] - 1)]
    pick += [min(tl["f_end"] + k, tl["frames"] - 1) for k in (3, 12, 40)]
    fr = Frames(path, probe(path), 0, 180, 320, FPS)
    tiles = [cv2.putText(fr.get(f).copy(), f"{i // 3} {f / FPS:.2f}s", (4, 314), 0, .45, (255, 255, 255), 1, cv2.LINE_AA)
             for i, f in enumerate(pick)]
    fr.close()
    per = 9
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % per)
    sheet = np.vstack([np.hstack(tiles[i:i + per]) for i in range(0, len(tiles), per)])
    Image.fromarray(sheet).save(proj / "work/result.jpg", quality=88)
    print(f"{tl['frames'] / FPS:.1f}s, {loud} LUFS, peak {peak} dBFS, {os.path.getsize(path) / 1e6:.1f} MB")
    print(f"look at {proj / 'work/result.jpg'}")
    print("CHECK FAILED: " + "; ".join(bad) if bad else "all checks passed")
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["analyze", "plan", "render"])
    ap.add_argument("project", type=Path)
    ap.add_argument("--seconds", type=float, default=18)
    ap.add_argument("--hook", default="", help="opening title; | breaks the line, *word* gets the red block")
    ap.add_argument("--draft", action="store_true", help="faster, smaller file")
    a = ap.parse_args()
    proj = a.project.resolve()
    if a.command == "analyze":
        analyze(proj)
    elif a.command == "plan":
        plan(proj, a.seconds, a.hook)
    else:
        render(proj, a.draft)
