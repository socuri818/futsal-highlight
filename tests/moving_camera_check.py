"""움직이는 카메라(들고 찍기·패닝) 회귀 테스트 — 2026-12-19 "움직이는 촬영한 풋살경기는 하이라이트가 아예 안잡혀"

샘플 영상(삼각대 고정)을 잘라 움직이는 카메라를 흉내 낸 두 영상을 만든다:
  pan   — 좌우·위아래로 천천히 패닝
  shaky — 패닝 + 손떨림
골대 박스(좌우 자동 배치)를 켜고 골 위주 모드로 분석했을 때:
  1) 고정 샘플은 moving=false, 움직이는 두 영상은 moving=true
  2) 움직이는 영상에서도 1:02 골(⚽ 골)이 담긴다 — 예전에는 shaky 에서 후보가 0개였다
     (잔디 비율이 흔들려 모든 클립이 '쉬는 시간'으로 지워짐)
  3) 움직이는 영상의 후보 수·시각이 고정 샘플과 같다 (골대 근거 🥅 만 빠짐)
  4) 3단계 안내에 '카메라가 움직이는 영상' 문구가 나온다

    python3 tests/moving_camera_check.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(ROOT, 'samples', 'futsal-sample-2m.mp4')
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')
PORT = int(os.environ.get('FHC_PORT', '8879'))
CROP = {
    'pan': "crop=w=iw*0.55:h=ih*0.7:x='(iw-ow)/2*(1+sin(t/2.2))':y='(ih-oh)/2*(1+0.4*sin(t/1.7))',scale=1280:720",
    'shaky': "crop=w=iw*0.5:h=ih*0.62:x='(iw-ow)/2*(1+0.9*sin(t/1.3)+0.06*sin(t*9))':"
             "y='(ih-oh)/2*(1+0.5*sin(t/1.1)+0.1*sin(t*11))',scale=1280:720",
}


def make_videos():
    os.makedirs(OUT, exist_ok=True)
    paths = {}
    for name, vf in CROP.items():
        p = os.path.join(OUT, 'moving_%s.mp4' % name)
        if not os.path.exists(p):
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', SAMPLE, '-vf', vf, '-c:v', 'libx264',
                            '-preset', 'veryfast', '-crf', '26', '-c:a', 'copy', p], check=True)
        paths[name] = p
    return paths


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


async def run_one(b, path):
    ctx = await b.new_context(viewport={'width': 1280, 'height': 800})
    await ctx.route("**://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
    await ctx.route("**://fonts.gstatic.com/**", lambda r: r.fulfill(status=204, body=""))
    pg = await ctx.new_page()
    errors = []
    pg.on('pageerror', lambda e: errors.append(str(e)))
    await pg.goto('http://127.0.0.1:%d/index.html' % PORT)
    await pg.wait_for_timeout(300)
    await pg.set_input_files('#fileInput', [path])
    await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0", timeout=30000)
    await pg.click('#toStep2')
    await pg.wait_for_timeout(800)
    await pg.click('#roiPreset')
    await pg.wait_for_timeout(800)
    moving = await pg.evaluate("""async () => { const s = __fhc.state;
        const m = await __fhc.analyzeMotion(s.files[0], s.roi.boxes, null, s.roi.center);
        return { moving: m.moving, actMed: m.actMed }; }""")
    await pg.evaluate("__fhc.scanAll()")
    await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=600000)
    clips = await pg.evaluate("__fhc.state.clips.map(c => ({ t: Math.round(c.peak), label: c.label, inc: c.included, basis: c.basis }))")
    note = await pg.evaluate("document.getElementById('candNote').textContent")
    await ctx.close()
    return {'moving': moving, 'clips': clips, 'note': note, 'errors': errors}


async def main():
    vids = make_videos()
    srv = socketserver.TCPServer(('127.0.0.1', PORT), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res = {}
    try:
        async with async_playwright() as p:
            b = await p.chromium.launch(args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required'])
            res['fixed'] = await run_one(b, SAMPLE)
            for name, path in vids.items():
                res[name] = await run_one(b, path)
            await b.close()
    finally:
        srv.shutdown()
        srv.server_close()
    print(json.dumps(res, ensure_ascii=False, indent=1))

    fails = []
    if res['fixed']['moving']['moving']:
        fails.append('고정 샘플이 움직이는 카메라로 잡힘')
    times_fixed = [c['t'] for c in res['fixed']['clips']]
    for name in CROP:
        r = res[name]
        if not r['moving']['moving']:
            fails.append('%s: 움직이는 카메라로 잡히지 않음 (actMed %.2f)' % (name, r['moving']['actMed']))
        if not any(c['inc'] and c['label'].startswith('⚽') and 58 <= c['t'] <= 66 for c in r['clips']):
            fails.append('%s: 1:02 골이 담기지 않음 %s' % (name, r['clips']))
        if [c['t'] for c in r['clips']] != times_fixed:
            fails.append('%s: 후보 시각이 고정 샘플과 다름 %s vs %s' % (name, [c['t'] for c in r['clips']], times_fixed))
        if '카메라가 움직이는 영상' not in r['note']:
            fails.append('%s: 안내 문구 없음' % name)
        if r['errors']:
            fails.append('%s: 페이지 에러 %s' % (name, r['errors']))
    if res['fixed']['errors']:
        fails.append('고정 샘플 페이지 에러 %s' % res['fixed']['errors'])
    if '카메라가 움직이는 영상' in res['fixed']['note']:
        fails.append('고정 샘플에 움직이는 카메라 안내가 나옴')
    print('ALL PASS' if not fails else 'FAIL\n- ' + '\n- '.join(fails))
    sys.exit(1 if fails else 0)


asyncio.run(main())
