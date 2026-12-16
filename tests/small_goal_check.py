"""작은/먼 골대 네트 흔들림이 큰 자동 배치 박스 안에서 살아남는지 점검한다.

합성 영상을 만들어
  - 화면 오른쪽(먼 쪽, x 84~87%)에 아주 작은 골대 네트(17×22px)를 두고
    3초씩 세 번(10s·30s·50s) 흔든다
  - 박스 안에는 선수가 계속 지나다닌다(작고 빠른 움직임 = 현실적인 방해 신호)
를 넣고, 좌우 자동 배치 박스(20%×68%)로 analyzeMotion 을 돌려
  격자·가중치 변형마다 '네트 장면 z' 가 '선수 통과 z' 보다 얼마나 큰지 비교한다.

사용:
    python3 tests/small_goal_check.py            # 합성 영상 생성 + 변형 비교
    FHC_KEEP=1 ...                               # 만든 영상 남기기
"""
import asyncio, http.server, socketserver, threading, os, functools, json, subprocess, sys
import numpy as np
from playwright.async_api import async_playwright

OUT = os.environ.get('FHC_SG_DIR', '/workspace/tmp-fh/small-goal')
PORT = int(os.environ.get('FHC_PORT', '8866'))
W, H, FPS, DUR = 640, 360, 15, 60
NET_X, NET_Y, NET_W, NET_H = 540, 190, 18, 24      # 먼 쪽 골대 네트 (화면 84%, 53%)
NET_TIMES = (10.0, 30.0, 50.0)
BOXES = [{'x': 0.0, 'y': 0.22, 'w': 0.2, 'h': 0.68},
         {'x': 0.8, 'y': 0.22, 'w': 0.2, 'h': 0.68}]
VARIANTS = [
    ('old 3x3 mix.6', {'grid': 3, 'cellTop': 3, 'cellMix': 0.6}),
    ('new 5x5 mix.75', {'grid': 5, 'cellTop': 3, 'cellMix': 0.75}),
    ('5x5 top5 mix.75', {'grid': 5, 'cellTop': 5, 'cellMix': 0.75}),
    ('5x5 mix.6', {'grid': 5, 'cellTop': 3, 'cellMix': 0.6}),
]


def make_video(path):
    """잔디 배경 + 먼 쪽 작은 골대 + 지나가는 선수 + 네트 흔들림."""
    rng = np.random.default_rng(11)
    base = np.zeros((H, W, 3), dtype=np.float32)
    base[:, :] = (34, 92, 46)
    # 잔디 줄무늬 + 텍스처
    tex = rng.normal(0, 9, (H, W, 1)).astype(np.float32)
    base += tex
    for i in range(0, W):
        if (i // 24) % 2 == 0:
            base[:, i] *= 1.06
    base[:, :, :] = np.clip(base, 0, 255)
    # 펜스(가로) — 정지 구조물
    base[118:124, :] = (150, 150, 140)
    for x in range(0, W, 26):
        base[96:118, x:x + 2] = (110, 110, 105)
    # 먼 쪽 골대 기둥·네트(흔들리지 않는 부분)
    base[NET_Y - 8:NET_Y, NET_X - 6:NET_X - 3] = (225, 225, 225)
    base[NET_Y - 8:NET_Y, NET_X + NET_W:NET_X + NET_W + 3] = (225, 225, 225)
    base[NET_Y - 8:NET_Y - 3, NET_X - 6:NET_X + NET_W + 3] = (205, 205, 200)
    frame0 = base.copy()

    n = int(FPS * DUR)
    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", str(FPS), "-i", "-",
         "-f", "lavfi", "-i", f"sine=f=180:d={DUR}", "-c:a", "aac", "-b:a", "64k",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
         "-shortest", path],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for i in range(n):
        t = i / FPS
        f = frame0.copy()
        # 네트 흔들림: 3초 창 안에서 밝기·위치가 미세하게 떨린다 (골대 네트 특유의 잔물결)
        for nt in NET_TIMES:
            ph = t - nt
            if 0 <= ph <= 3.0:
                amp = np.exp(-((ph - 0.35) ** 2) / 0.12) * 100
                jx = int(round(np.sin(ph * 17) * 1.4))
                jy = int(round(np.sin(ph * 11 + 1) * 1.0))
                yy = slice(NET_Y + jy, NET_Y + NET_H + jy)
                xx = slice(NET_X + jx, NET_X + NET_W + jx)
                f[yy, xx] = np.clip(f[yy, xx] + amp, 0, 255)
                # 네트 격자 무늬도 함께 떨린다
                f[yy, xx.start:xx.stop:4] += amp * 0.5
        # 선수: 박스 안을 계속 가로지른다 (오른쪽 박스 → 왼쪽 박스 순환)
        px = int((t * 55) % (W + 200)) - 100
        py = 205
        f[py:py + 40, max(0, px):max(0, px) + 16] = (18, 26, 66)
        ff.stdin.write(np.clip(f, 0, 255).astype(np.uint8).tobytes())
    ff.stdin.close()
    ff.wait()


RUN = """
async ({boxes}) => {
  const f = __fhc.state.files[0];
  const s = await __fhc.analyzeMotion(f, boxes);
  if (!s) return null;
  return {z: Array.prototype.slice.call(s.z), t: Array.prototype.slice.call(s.times),
          med: s.med, sigma: s.sigma, skipped: s.skipped};
}
"""


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=120000, step=200):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


def at(res, t0, span=2.0):
    """t0 ± span 안의 최대 z."""
    best = -99.0
    for i, t in enumerate(res['t']):
        if abs(t - t0) <= span:
            best = max(best, res['z'][i])
    return round(best, 2)


async def main():
    os.makedirs(OUT, exist_ok=True)
    video = os.path.join(OUT, 'small_goal.mp4')
    if not os.path.exists(video):
        make_video(video)
    Hd = functools.partial(http.server.SimpleHTTPRequestHandler, directory='/workspace')
    srv = Q(("127.0.0.1", PORT), Hd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'video': video, 'net_times': NET_TIMES, 'variants': {}}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={'width': 420, 'height': 900}, is_mobile=True, has_touch=True)
        pg = await ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await pg.wait_for_timeout(400)
        await pg.set_input_files('#fileInput', video)
        await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        for name, cfg in VARIANTS:
            await pg.close()
            pg = await ctx.new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
            await pg.wait_for_timeout(300)
            await pg.set_input_files('#fileInput', video)
            await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
            await pg.evaluate("(c)=>{Object.assign(__fhc.MOTION,c)}", cfg)
            res = await pg.evaluate(RUN, {'boxes': BOXES})
            net = [at(res, t) for t in NET_TIMES]
            z = res['z']
            srt = sorted(z)
            row = {
                'net_z': net, 'net_min': min(net),
                'z_max': round(srt[-1], 2), 'z_p99': round(srt[int(len(z) * 0.99) - 1], 2),
                'sigma': round(res['sigma'], 3), 'median': round(res['med'], 3),
                'n_gt_2.2': sum(1 for v in z if v > 2.2), 'skipped': res['skipped'],
                # 네트 장면이 전체 상위 10위 안에 드는지 (후보로 뽑히는지)
                'net_rank_in_top': [int(sum(1 for v in z if v > zn)) + 1 for zn in net],
            }
            out['variants'][name] = row
            print(name, json.dumps(row, ensure_ascii=False), flush=True)
        out['errors'] = errs
        await b.close()
    srv.shutdown()
    json.dump(out, open(os.path.join(OUT, 'result.json'), 'w'), ensure_ascii=False, indent=2)


asyncio.run(main())
