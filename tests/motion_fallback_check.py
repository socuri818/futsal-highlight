"""소리를 못 읽어도(오디오 디코딩 실패) 골대 움직임만으로 후보를 찾는지 점검한다.

아이폰 Safari 에서 `decodeAudioData` 가 실패하면 예전 코드는 `continue` 로 빠져나가
골대 움직임 분석조차 하지 않아 후보가 0개가 됐다(2026-12-16 신고).
이 테스트는 `__fhc.hooks.decodeAudio` 를 실패하도록 바꿔 그 상황을 재현하고,
- 후보가 0개가 아니고 모두 basis="motion" 인지
- 안내 문구에 "골대 움직임으로 N개" 가 나오는지
- 소리 정상 모드와 후보가 겹치는지(장면을 놓치지 않는지)
를 확인한다.

사용:
    FHC_REAL=/workspace/tmp-fh/real120.mp4 python3 tests/motion_fallback_check.py
    (FHC_REAL 을 주지 않으면 합성 영상 tests/make_test_videos.py 결과를 쓴다)
"""
import asyncio, http.server, socketserver, threading, os, functools, json

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '')
PORT = int(os.environ.get('FHC_PORT', '8877'))
SHOT = os.environ.get('FHC_SHOT', '/workspace/tmp-fh/motion-fallback.png')


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=300000, step=200):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def clips(pg):
    return await pg.evaluate("""JSON.parse(JSON.stringify(__fhc.state.clips.map(c=>({
        peak:+c.peak.toFixed(2), start:+c.start.toFixed(2), end:+c.end.toFixed(2),
        label:c.label, basis:c.basis||null,
        motionZ:c.motionZ==null?null:+c.motionZ.toFixed(2)}))))""")


async def scan(pg, sens):
    await pg.click('.tab[data-go="2"]')
    await pg.wait_for_timeout(150)
    await pg.click(f'[data-sens="{sens}"]')
    await pg.wait_for_timeout(100)
    t0 = asyncio.get_event_loop().time()
    await pg.click('#scanBtn')
    ok = await wait_for(pg, "__fhc.state.busy===false && __fhc.state.scanned===true")
    return {'ok': ok, 'sec': round(asyncio.get_event_loop().time() - t0, 1),
            'count': await pg.evaluate("__fhc.state.clips.length"),
            'clips': await clips(pg),
            'note': (await pg.inner_text('#candNote')).strip(),
            'hint': (await pg.inner_text('#scanHint')).strip(),
            'audioStats': await pg.evaluate("__fhc.audioStats()")}


async def main():
    H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'file': os.path.basename(REAL)}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(viewport={'width': 420, 'height': 900}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)
        pg = await ctx.new_page()
        errors = []
        pg.on("console", lambda m: errors.append([m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
        src = REAL
        if not src:
            alt = os.path.join('/workspace/tmp-fh/case/test_q1.mp4')
            src = alt if os.path.exists(alt) else os.path.join(ROOT, 'futsal-highlight/preview-mobile.png')
        url = src if src.startswith('http') else ('http://127.0.0.1:%d/%s' % (PORT, src.lstrip('/')))
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await pg.wait_for_timeout(400)
        local = src if os.path.isabs(src) else os.path.join('/workspace', src)
        await pg.set_input_files('#fileInput', local)
        out['upload_ok'] = await wait_for(
            pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0", timeout=120000)
        out['duration'] = await pg.evaluate("__fhc.state.files[0].duration")

        await pg.click('.tab[data-go="2"]')
        await pg.wait_for_timeout(200)
        await pg.click('.roi-head .switch')
        await wait_for(pg, "__fhc.state.roi.on===true", timeout=30000)
        await pg.click('#roiPreset')
        await pg.wait_for_timeout(500)
        out['roi_boxes'] = await pg.evaluate(
            "JSON.parse(JSON.stringify(__fhc.state.roi.boxes.map(b=>[+b.x.toFixed(2),+b.y.toFixed(2),+b.w.toFixed(2),+b.h.toFixed(2)])))")

        # 1) 정상 모드 (비교 기준)
        out['normal'] = await scan(pg, 'high')

        # 2) 오디오 디코딩만 강제로 실패시킨 모드 — 예전에는 여기서 후보 0개가 됐다
        out['mock_set'] = await pg.evaluate("""(()=>{
            if (!window.__fhc.hooks) return 'no-hooks';
            __fhc.hooks.decodeAudio = async () => { const e = new Error('mock'); e.code = 'decode-failed'; throw e; };
            return 'ok';
        })()""")
        out['noaudio'] = await scan(pg, 'high')

        n = out['noaudio']
        out['check'] = {
            'not_empty': n['count'] > 0,
            'all_motion_basis': all(c['basis'] == 'motion' for c in n['clips']),
            'note_mentions_motion': '골대 움직임' in n['note'],
            'hint_mentions_motion': '골대 움직임' in n['hint'],
            'failure_code_kept': 'decode-failed' in (n['note'] + n['hint']),
            'motion_peaks': [c['peak'] for c in n['clips']],
        }
        # 정상 모드에서 찾은 장면을 소리 없이도 5초 안에서 건드리는지
        hit = 0
        for c in out['normal']['clips']:
            if any(abs(c['peak'] - m['peak']) <= 5.0 for m in n['clips']):
                hit += 1
        out['check']['scenes_overlap'] = {'hit': hit, 'of': len(out['normal']['clips'])}

        out['errors'] = errors
        out['shot'] = SHOT
        try:
            await pg.screenshot(path=SHOT, full_page=True)
        except Exception:
            pass
        await ctx.close()
        await b.close()
    srv.shutdown()
    c = out.get('check', {})
    ok = (out.get('mock_set') == 'ok' and out['noaudio']['ok'] and c.get('not_empty')
          and c.get('all_motion_basis') and c.get('note_mentions_motion')
          and c.get('failure_code_kept') and not out['errors'])
    out['RESULT'] = 'ALL PASS' if ok else 'FAIL'
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
