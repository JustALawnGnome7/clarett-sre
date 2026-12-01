#!/usr/bin/env python3
"""Analogue-path latency by cross-correlation and group delay.

Plays white noise on playback PCM OUT (routed to Analogue Output OUT, cabled to input IN) and the same
noise on playback PCM REF (looped digitally to capture "PCM DST"), records both, and measures the
analogue path against the digital reference, so the driver's and engine's share (32 frames) cancels:

  impulse peak   the largest sample of the measured impulse response (what rt_latency.sh's click
                 finds; for white noise this is the cross-correlation peak), with a parabolic
                 sub-frame estimate (biased by up to ~0.2 frame on a band-limited peak: trust the fit)
  centroid       the energy centroid of the impulse response
  group delay    -dphase/domega of H(f) = ANA/REF, median per band, and a coherence-weighted
                 straight-line fit over 100 Hz - 0.4 fs. Flat = linear-phase filters, and that value
                 is the latency; rising with frequency = minimum-phase filters, which pull the peak
                 ahead of the low-band delay.

Run as your user:  python3 xcorr_latency.py <card> [rate ...]   (default 48000 96000 192000)
Env: OUT (default 1; on a Red, Monitor L/R = 1/2, Line Output 1 = 7), IN (default OUT),
BENCH_LOG_DIR (log xcorr_latency.log, default ./), LEVEL (noise RMS in dBFS, default -20),
KEEP=1 keeps the two captured channels as <rate>.f64 (ana, ref interleaved) in BENCH_LOG_DIR.
For the run: PipeWire's profile off; Analogue Output OUT fed from playback PCM OUT (on a Clarett also
software volume at 0 dB), capture IN from Analogue IN, PCM REF -> capture "PCM DST", every other
route from those two playback channels Off. All restored at exit. On a Red, set the input's mode to
Line first (the script leaves mode, gain and output level as set). Needs numpy (python3-numpy).
"""
import os
import re
import subprocess
import sys
import threading
import time

try:
    import numpy as np
except ImportError:
    sys.exit("needs numpy: sudo dnf install python3-numpy")

# id: capture channels, playback channels, reference playback channel, its capture destination,
# Red (capture names unpadded, output level left alone)
MODELS = {
    "C2Pre": (14, 4, 3, 13, False),
    "C4Pre": (20, 8, 7, 19, False),
    "C8Pre": (20, 20, 7, 19, False),
    "C8PreX": (28, 28, 7, 27, False),
    "R8Line": (60, 64, 31, 31, True),
    "R4Pre": (60, 64, 31, 31, True),
}
LEAD_S, NOISE_S, TAIL_S = 2.0, 2.0, 0.5  # lead covers the converter mute after a rate change
SEG = 8192  # Welch segment for the transfer function


def amixer(card, *args):
    return subprocess.run(["amixer", "-c", str(card), *args], check=True,
                          capture_output=True, text=True).stdout


def enum_controls(card):
    """{name: (current item name, its index)} for every ENUMERATED control."""
    out, cur, res = amixer(card, "contents"), None, {}
    for line in out.splitlines():
        m = re.match(r"numid=\d+,iface=\w+,name='(.*)'", line)
        if m:
            cur = [m.group(1), [], None]
            continue
        if cur is None:
            continue
        m = re.match(r"\s*; Item #\d+ '(.*)'", line)
        if m:
            cur[1].append(m.group(1))
            continue
        m = re.match(r"\s*: values=(\d+)", line)
        if m and cur[1]:
            res[cur[0]] = (cur[1][int(m.group(1))], m.group(1))
            cur = None
    return res


def cget(card, name):
    m = re.search(r": values=(\S+)", amixer(card, "cget", f"name={name}"))
    return m.group(1).split(",")[0]


class Routing:
    def __init__(self, card):
        self.card, self.saved = card, []
        self.pw = self.pwprof = None

    def setup(self, red, out, inp, ref, dst):
        card = self.card
        bdf = os.path.basename(os.path.realpath(f"/sys/class/sound/card{card}/device"))
        key = "pci-" + bdf.replace(":", "_")
        try:
            short = subprocess.run(["pactl", "list", "cards", "short"], capture_output=True,
                                   text=True).stdout
            for l in short.splitlines():
                f = l.split()
                if len(f) > 1 and key in f[1]:
                    self.pw = f[1]
            if self.pw:
                long = subprocess.run(["pactl", "list", "cards"], capture_output=True,
                                      text=True).stdout
                mine = False
                for l in long.splitlines():
                    if l.strip().startswith("Name:"):
                        mine = l.split()[1] == self.pw
                    elif mine and "Active Profile:" in l:
                        self.pwprof = l.split()[2]
                        break
                subprocess.run(["pactl", "set-card-profile", self.pw, "off"], check=True)
        except FileNotFoundError:
            pass
        enums = enum_controls(card)
        for name, (item, idx) in enums.items():
            if item in (f"PCM {out}", f"PCM {ref}"):
                self.set(name, "Off", idx)
        capname = f"PCM {inp} Capture Enum" if red else f"PCM {inp:02d} Capture Enum"
        if not red:
            self.set(f"Line Out {out} Volume Control Playback Enum", "off")
            self.set(f"Line {out} Playback Volume", "127")
        self.set(f"Analogue Output {out} Playback Enum", f"PCM {out}")
        self.set(capname, f"Analogue {inp}")
        self.set(f"PCM {dst} Capture Enum", f"PCM {ref}")

    def set(self, name, value, old=None):
        if old is None:
            old = cget(self.card, name)
        self.saved.append((name, old))
        amixer(self.card, "-q", "cset", "--", f"name={name}", value)

    def restore(self):
        for name, value in reversed(self.saved):
            try:
                amixer(self.card, "-q", "cset", "--", f"name={name}", value)
            except subprocess.CalledProcessError as e:
                print(f"restore {name}: {e}", file=sys.stderr)
        if self.pw and self.pwprof:
            subprocess.run(["pactl", "set-card-profile", self.pw, self.pwprof])


def run_leg(card, rate, pb, ch, out, ref, inp, exp, level_db):
    """Play the noise and return (ana, ref) captures as float64 arrays."""
    rng = np.random.default_rng(1)
    n_lead, n_noise, n_tail = (int(rate * s) for s in (LEAD_S, NOISE_S, TAIL_S))
    total = n_lead + n_noise + n_tail
    sigma = 10 ** (level_db / 20)
    noise = np.clip(rng.standard_normal(n_noise) * sigma, -0.9, 0.9)
    sig = np.zeros(total)
    sig[n_lead:n_lead + n_noise] = noise
    # S32_LE, 24-bit significant (low byte zero)
    pcm = (np.round(sig * (2 ** 23 - 1)).astype(np.int32) << 8)
    dev = f"hw:{card},0"
    fmt = ["-q", "-t", "raw", "-f", "S32_LE", "-r", str(rate), "-D", dev]
    rec_frames = total + int(rate * 0.5)
    rec = subprocess.Popen(["arecord", *fmt, "-c", str(ch), "-s", str(rec_frames)],
                           stdout=subprocess.PIPE)
    got = []

    def reader():
        fb = ch * 4
        buf = b""
        while True:
            d = rec.stdout.read(1 << 20)
            if not d:
                break
            buf += d
            n = len(buf) // fb
            if n:
                a = np.frombuffer(buf[:n * fb], dtype="<i4").reshape(n, ch)
                got.append(a[:, [inp - 1, exp - 1]].astype(np.float64) / 2 ** 31)
                buf = buf[n * fb:]

    t = threading.Thread(target=reader)
    t.start()
    time.sleep(0.3)
    play = subprocess.Popen(["aplay", *fmt, "-c", str(pb)], stdin=subprocess.PIPE)
    step = 4096
    frame = np.zeros((step, pb), dtype="<i4")
    try:
        for i in range(0, total, step):
            blk = pcm[i:i + step]
            frame[:] = 0
            frame[:len(blk), out - 1] = blk
            frame[:len(blk), ref - 1] = blk
            play.stdin.write(frame[:len(blk)].tobytes())
        play.stdin.close()
    except BrokenPipeError:
        pass
    prc = play.wait()
    t.join()
    rrc = rec.wait()
    if prc or rrc:
        raise RuntimeError(f"aplay rc={prc} arecord rc={rrc}")
    cap = np.concatenate(got)
    return cap[:, 0], cap[:, 1]


def analyse(ana, ref, rate):
    """Returns a dict of the delay figures (frames, analogue path against the reference)."""
    e = np.abs(ref) > 1e-6
    if not e.any():
        raise RuntimeError("digital reference is silent")
    first, last = np.argmax(e), len(e) - np.argmax(e[::-1])
    lo, hi = max(first - 2048, 0), min(last + 2048, len(ref))
    a, r = ana[lo:hi], ref[lo:hi]
    peak_db = 20 * np.log10(np.max(np.abs(a)) + 1e-12)
    # impulse response by regularised deconvolution (white-ish input, so close to xcorr)
    n = 1 << int(np.ceil(np.log2(2 * len(a))))
    A, R = np.fft.rfft(a, n), np.fft.rfft(r, n)
    h = np.fft.irfft(A * np.conj(R) / (np.abs(R) ** 2 + 1e-9 * np.max(np.abs(R) ** 2)), n)
    maxlag = 4096
    win = np.concatenate([h[-maxlag:], h[:maxlag]])  # lags -maxlag .. maxlag-1
    k = int(np.argmax(np.abs(win)))
    lag = k - maxlag
    pol = "+" if win[k] > 0 else "-"
    y0, y1, y2 = np.abs(win[k - 1]), np.abs(win[k]), np.abs(win[k + 1])
    sub = lag + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2) if (y0 - 2 * y1 + y2) else float(lag)
    span = win[max(k - 256, 0):k + 256] ** 2
    lags = np.arange(max(k - 256, 0), max(k - 256, 0) + len(span)) - maxlag
    centroid = float(np.sum(span * lags) / np.sum(span))
    # transfer function, integer lag removed first so the phase stays small
    a_s = np.roll(a, -lag)
    nseg = (len(a_s) - SEG) // (SEG // 2) + 1
    w = np.hanning(SEG)
    sxy = sxx = syy = 0
    for i in range(nseg):
        x = np.fft.rfft(r[i * SEG // 2:i * SEG // 2 + SEG] * w)
        y = np.fft.rfft(a_s[i * SEG // 2:i * SEG // 2 + SEG] * w)
        sxy = sxy + np.conj(x) * y
        sxx = sxx + np.abs(x) ** 2
        syy = syy + np.abs(y) ** 2
    H = sxy / sxx
    coh = np.abs(sxy) ** 2 / (sxx * syy)
    f = np.fft.rfftfreq(SEG, 1 / rate)
    ph = np.unwrap(np.angle(H))
    gd = -np.gradient(ph, 2 * np.pi * f / rate) + lag  # frames
    ok = (coh > 0.9) & (f >= 100) & (f <= 0.4 * rate)
    bands = {}
    for b0, b1 in ((100, 1000), (1000, 5000), (5000, 10000), (10000, 20000),
                   (20000, 40000), (40000, 0.4 * rate)):
        if b0 >= 0.4 * rate:
            continue
        m = ok & (f >= b0) & (f < b1)
        bands[f"{b0 / 1000:g}-{b1 / 1000:g}k"] = float(np.median(gd[m])) if m.any() else None
    fit = None
    if ok.sum() > 10:
        wgt = coh[ok]
        slope = np.polyfit(2 * np.pi * f[ok] / rate, ph[ok], 1, w=wgt)[0]
        fit = -slope + lag
    return dict(peak=lag, sub=sub, centroid=centroid, pol=pol, bands=bands, fit=fit,
                coh=float(np.median(coh[(f >= 100) & (f <= 0.4 * rate)])), level=peak_db)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    card = int(sys.argv[1])
    rates = [int(x) for x in sys.argv[2:]] or [48000, 96000, 192000]
    cid = open(f"/proc/asound/card{card}/id").read().strip()
    if cid not in MODELS:
        sys.exit(f"unsupported card id {cid}")
    ch, pb, ref, dst, red = MODELS[cid]
    out = int(os.environ.get("OUT", 1))
    inp = int(os.environ.get("IN", out))
    level = float(os.environ.get("LEVEL", -20))
    logdir = os.environ.get("BENCH_LOG_DIR", os.getcwd())
    keep = os.environ.get("KEEP") == "1"
    src = open("/sys/module/snd_clarett/srcversion").read().strip()
    logf = open(os.path.join(logdir, "xcorr_latency.log"), "a")

    def say(s):
        print(s)
        logf.write(s + "\n")
        logf.flush()

    routing = Routing(card)
    try:
        routing.setup(red, out, inp, ref, dst)
        say(f"== {time.ctime()} xcorr latency card {card} {cid}: Analogue Out {out} -> cable -> "
            f"Analogue In {inp} (ch {inp}) against PCM {ref} -> ch {dst}, noise {level:g} dBFS RMS "
            f"(srcversion {src})")
        time.sleep(0.5)
        for rate in rates:
            ana, r = run_leg(card, rate, pb, ch, out, ref, inp, dst, level)
            if keep:
                np.stack([ana, r], 1).tofile(os.path.join(logdir, f"xcorr_{cid}_{rate}.f64"))
            d = analyse(ana, r, rate)
            bands = ", ".join(f"{k} {v:.2f}" if v is not None else f"{k} -"
                              for k, v in d["bands"].items())
            fit = f"{d['fit']:.2f}" if d["fit"] is not None else "-"
            say(f"-- {rate} Hz: impulse peak {d['peak']} ({d['sub']:.2f}), centroid "
                f"{d['centroid']:.2f}, polarity {d['pol']}; group delay {bands}; fit {fit} frames; "
                f"coherence {d['coh']:.3f}, analogue peak {d['level']:.1f} dBFS")
    finally:
        routing.restore()


if __name__ == "__main__":
    main()
