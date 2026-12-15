import numpy as np, wave, subprocess, os

SR = 44100
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')


def make_wav(path, dur, peaks):
    n = int(SR * dur)
    t = np.arange(n) / SR
    rng = np.random.default_rng(7)
    x = 0.006 * np.sin(2 * np.pi * 120 * t) + 0.004 * rng.standard_normal(n)
    for p in peaks:
        L = 3.2
        i0 = int(p * SR)
        i1 = min(n, int((p + L) * SR))
        seg = np.arange(i1 - i0) / SR
        env = np.minimum(1, seg / 0.15) * np.minimum(1, (L - seg) / 0.5)
        burst = (0.75 * np.sin(2 * np.pi * 700 * seg)
                 + 0.35 * np.sin(2 * np.pi * 1400 * seg)
                 + 0.2 * np.random.default_rng(int(p)).standard_normal(len(seg)))
        x[i0:i1] += env * burst
    x = np.clip(x, -1, 1)
    st = np.stack([x, x], axis=1)
    with wave.open(path, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((st * 32767).astype('<i2').tobytes())


def gen(name, dur, peaks, vcodec='libx264', acodec='aac', extra=None):
    path = os.path.join(OUT, name)
    wav = path.rsplit('.', 1)[0] + '.wav'
    make_wav(wav, dur, peaks)
    cmd = ["ffmpeg", "-y", "-f", "lavfi",
           "-i", f"color=c=0x0b1116:s=640x360:r=15:d={dur}", "-i", wav,
           "-map", "0:v", "-map", "1:a"]
    if vcodec == 'libx264':
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", vcodec, "-b:v", "800k"]
    cmd += ["-c:a", acodec, "-b:a", "128k", "-shortest"]
    if extra:
        cmd += extra
    cmd += [path]
    subprocess.run(cmd, check=True, capture_output=True)
    os.remove(wav)
    print("ok", name, os.path.getsize(path), "bytes")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    gen("test_q1.mp4", 45, (18.0, 38.0))
    gen("test_q2.mp4", 40, (12.0, 30.0))
    gen("test_q1.webm", 45, (18.0, 38.0), 'libvpx', 'libopus')
    gen("test_q2.webm", 40, (12.0, 30.0), 'libvpx', 'libopus')
