"""`🥅 문전 움직임`(basis="motion") 단독 후보가 완전히 빠졌는지 점검한다.

2026-12-16 사용자 요청: "문전움직임은 쓸모가 없을것 같아 이렇게 편집되는건 제외해주고
골대 박스 지정한 부분만 반응 감지 + 감지 안될땐 소리로 하이라이트 잡게 해줘".

확인하는 것
- 정상 분석(민감 + 좌우 골대 자동 배치)에서 basis="motion" 후보가 **0개**
  → 남는 근거는 `🥅 골대+소리`(both) 와 `🔊 환호`(audio) 뿐
- 3단계 요약(`#candNote`)·분석 안내(`#scanHint`)에 `문전 움직임` 문구가 없는지
- 소리를 못 읽는 상황(오디오 디코딩 실패)에서는 후보를 0개로 두고
  "소리를 읽지 못해 하이라이트를 잡지 못했어요"라고만 안내하는지
  (예전처럼 움직임만으로 억지 후보를 만들지 않는다)
- 콘솔 에러 0건

사용:
    FHC_REAL=/workspace/tmp-fh/real120.mp4 python3 tests/motion_fallback_check.py
    (FHC_REAL 을 주지 않으면 /workspace/attachments/2026-12-16 의 실제 영상을 쓴다)
"""
import asyncio, http.server, socketserver, threading, os, functools, json

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
DEFAULT_REAL = ('/workspace/attachments/2026-12-16/'
                '풋살_하이라이트_20261216_0900-08160f085aae4a57a95b69044e553254.mp4')
REAL = os.environ.get('FHC_REAL') or (DEFAULT_REAL if os.path.exists(DEFAULT_REAL) else '/workspace/tmp-fh/real120.mp4')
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
            'badges': await pg.eval_on_selector_all('.clip .basis', "els=>els.map(e=>e.textContent)"),
            'note': (await pg.inner_text('#candNote')).strip() if await pg.evaluate(
                "!document.getElementById('candNote').hidden") else '',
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
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await pg.wait_for_timeout(400)
        await pg.set_input_files('#fileInput', REAL)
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

        # 1) 정상 모드 — motion 단독 후보가 사라졌는지
        out['normal'] = await scan(pg, 'high')

        # 2) 오디오 디코딩만 강제로 실패 — 후보를 만들지 않고 안내만
        out['mock_set'] = await pg.evaluate("""(()=>{
            if (!window.__fhc.hooks) return 'no-hooks';
            __fhc.hooks.decodeAudio = async () => { const e = new Error('mock'); e.code = 'decode-failed'; throw e; };
            return 'ok';
        })()""")
        out['noaudio'] = await scan(pg, 'high')

        n = out['normal']
        z = out['noaudio']
        out['check'] = {
            'normal_has_candidates': n['count'] > 0,
            'normal_no_motion_basis': all(c['basis'] != 'motion' for c in n['clips']),
            'normal_basis_only_audio_both': all(c['basis'] in ('audio', 'both') for c in n['clips']),
            'normal_has_both': any(c['basis'] == 'both' for c in n['clips']),
            'normal_has_audio': any(c['basis'] == 'audio' for c in n['clips']),
            'no_motion_badge_in_dom': all('문전' not in t for t in n['badges']),
            'note_no_motion_text': '문전' not in n['note'],
            'hint_no_motion_text': '문전' not in n['hint'],
            'basis_counts': {bb: sum(1 for c in n['clips'] if c['basis'] == bb)
                             for bb in ('audio', 'both', 'motion')},
            'noaudio_zero_clips': z['count'] == 0,
            'noaudio_hint_explains': '소리를 읽지 못해 하이라이트를 잡지 못했어요' in z['hint'],
            'noaudio_note_explains': '소리를 읽지 못해 하이라이트를 잡지 못했어요' in z['note'],
            'failure_code_kept': 'decode-failed' in (z['note'] + z['hint']),
            'noaudio_no_motion_text': '문전' not in (z['note'] + z['hint']),
            'peaks': [c['peak'] for c in n['clips']],
        }

        out['errors'] = errors
        out['shot'] = SHOT
        try:
            await pg.screenshot(path=SHOT, full_page=True)
        except Exception:
            pass
        await ctx.close()
        await b.close()
    srv.shutdown()
    c = out['check']
    ok = (out.get('mock_set') == 'ok' and out['normal']['ok'] and out['noaudio']['ok']
          and all(v is True for k, v in c.items() if isinstance(v, bool))
          and not out['errors'])
    out['RESULT'] = 'ALL PASS' if ok else 'FAIL'
    out['failed'] = [k for k, v in c.items() if v is not True and isinstance(v, bool)]
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
