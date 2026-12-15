"""실제 풋살 영상으로 '골대 영역(ROI) + 골대 움직임 결합' 하이라이트 탐지를 검증한다.

사용:
    FHC_REAL=/workspace/attachments/<날짜>/<영상>.mp4 python3 tests/roi_motion_check.py

확인하는 것
- 골대 토글 ON → 첫 프레임 캔버스 표시, 마우스 드래그로 박스 2개 그리기, × 삭제, 자동 배치
- 오디오 단독 분석 결과(기준)와 결합 분석 결과의 개수·근거 배지 비교
- 골대 움직임 z 점수(median+MAD)와 후보별 audioZ/motionZ
- 토글 OFF로 되돌리면 기존 오디오 단독 결과와 똑같아지는지
"""
import asyncio, http.server, socketserver, threading, os, functools, json

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '')
PORT = int(os.environ.get('FHC_PORT', '8825'))
SHOT = os.environ.get('FHC_SHOT', '/workspace/tmp-fh/roi-check.png')


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=180000, step=150):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def clips(pg):
    return await pg.evaluate("""JSON.parse(JSON.stringify(__fhc.state.clips.map(c=>({
        q:c.fileId, peak:+c.peak.toFixed(2), start:+c.start.toFixed(2), end:+c.end.toFixed(2),
        label:c.label, basis:c.basis||null,
        audioZ:c.audioZ==null?null:+c.audioZ.toFixed(2),
        motionZ:c.motionZ==null?null:+c.motionZ.toFixed(2), norm:+c.strength.toFixed(2)}))))""")


async def scan(pg, sens):
    # 단계별 탭 UI — 2단계(분석)로 돌아간 뒤 감도·스캔 버튼을 누른다
    await pg.click('.tab[data-go="2"]')
    await pg.wait_for_timeout(150)
    await pg.click(f'[data-sens="{sens}"]')
    await pg.wait_for_timeout(100)
    t0 = asyncio.get_event_loop().time()
    await pg.click('#scanBtn')
    ok = await wait_for(pg, "__fhc.state.busy===false && __fhc.state.clips.length>0", timeout=300000)
    secs = round(asyncio.get_event_loop().time() - t0, 1)
    return {'ok': ok, 'sec': secs, 'clips': await clips(pg), 'hint': await pg.inner_text('#scanHint')}


async def pt(pg, nx, ny):
    b = await pg.locator('#roiCanvas').bounding_box()
    return b['x'] + nx * b['width'], b['y'] + ny * b['height']


async def drag(pg, a, b):
    await pg.locator('#roiCanvas').scroll_into_view_if_needed()
    await pg.wait_for_timeout(80)
    x1, y1 = await pt(pg, a[0], a[1])
    x2, y2 = await pt(pg, b[0], b[1])
    await pg.mouse.move(x1, y1)
    await pg.mouse.down()
    await pg.mouse.move((x1 + x2) / 2, (y1 + y2) / 2, steps=6)
    await pg.mouse.move(x2, y2, steps=6)
    await pg.mouse.up()
    await pg.wait_for_timeout(200)


async def boxes(pg):
    return await pg.evaluate("JSON.parse(JSON.stringify(__fhc.state.roi.boxes.map(b=>({x:+b.x.toFixed(3),y:+b.y.toFixed(3),w:+b.w.toFixed(3),h:+b.h.toFixed(3)}))))")


async def main():
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'file': os.path.basename(REAL)}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(viewport={'width': 420, 'height': 900}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)
        pg = await ctx.new_page()
        errors = []
        pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await pg.wait_for_timeout(400)
        await pg.set_input_files('#fileInput', REAL)
        out['upload_ok'] = await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        out['duration'] = await pg.evaluate("__fhc.state.files[0].duration")
        out['roi_off_default'] = await pg.evaluate("__fhc.state.roi.on===false")
        out['scan_btn_off'] = (await pg.inner_text('#scanBtn')).strip()

        # 1) 골대 토글 OFF — 기존 오디오 단독 분석 (기준)
        out['audio_only'] = await scan(pg, 'normal')

        # 2) 골대 토글 ON — 첫 프레임 + 박스 그리기 (2단계 화면으로 이동)
        await pg.click('.tab[data-go="2"]')
        await pg.wait_for_timeout(150)
        await pg.click('.roi-head .switch')
        out['roi_on'] = await wait_for(pg, "__fhc.state.roi.on===true && !document.getElementById('roiStage').hidden && document.getElementById('roiCanvas').width>320")
        out['roi_canvas'] = await pg.evaluate("(()=>{const c=document.getElementById('roiCanvas');return {w:c.width,h:c.height,shown:!document.getElementById('roiStage').hidden}})()")
        out['roi_empty_hidden'] = await pg.evaluate("document.getElementById('roiEmpty').hidden")
        out['scan_btn_on'] = (await pg.inner_text('#scanBtn')).strip()

        # 마우스 드래그로 첫 박스
        await drag(pg, (0.02, 0.24), (0.22, 0.90))
        out['drag1_boxes'] = await boxes(pg)
        # 두 번째 박스
        await drag(pg, (0.78, 0.24), (0.98, 0.90))
        out['drag2_boxes'] = await boxes(pg)
        # 세 번째 드래그 → 2개 유지(먼저 만든 박스가 바뀜)
        await drag(pg, (0.40, 0.30), (0.60, 0.60))
        out['drag3_boxes'] = await boxes(pg)

        # × 삭제: 두 번째 박스의 삭제 핸들 위치 계산해서 클릭
        await pg.locator('#roiCanvas').scroll_into_view_if_needed()
        await pg.wait_for_timeout(80)
        bb = await boxes(pg)
        cv = await pg.evaluate("(()=>{const c=document.getElementById('roiCanvas');return {w:c.width,h:c.height}})()")
        if len(bb) >= 2:
            bx = bb[-1]
            r0 = max(11, cv['w'] * 0.024)
            hx = (bx['x'] + bx['w']) - (r0 + 4) / cv['w']
            hy = bx['y'] + (r0 + 4) / cv['h']
            x, y = await pt(pg, hx, hy)
            await pg.mouse.click(x, y)
            await pg.wait_for_timeout(250)
        out['after_delete_boxes'] = await boxes(pg)

        # 좌우 자동 배치
        await pg.click('#roiPreset')
        await pg.wait_for_timeout(600)
        out['preset_boxes'] = await boxes(pg)
        stage = os.environ.get('FHC_SHOT_STAGE', '/workspace/tmp-fh/roi-stage.png')
        try:
            await pg.locator('#roiStage').screenshot(path=stage)
            out['stage_shot'] = stage
        except Exception as e:
            out['stage_shot'] = 'fail: ' + str(e)
        out['roi_hint'] = await pg.inner_text('#roiHint')

        # 3) 결합 분석 (민감도별)
        out['roi_normal'] = await scan(pg, 'normal')

        # 골대 움직임 z 시계열 요약 (직접 호출)
        series = await pg.evaluate("""async () => {
            const f = __fhc.state.files[0];
            const s = await __fhc.analyzeMotion(f, __fhc.state.roi.boxes);
            if (!s) return null;
            const rows = [];
            for (let i = 0; i < s.times.length; i++) rows.push([+s.times[i].toFixed(2), +s.energy[i].toFixed(2), +s.z[i].toFixed(2)]);
            return {step: s.step, med: s.med, sigma: s.sigma, skipped: s.skipped, regions: s.regions, rows: rows};
        }""")
        out['motion_series'] = series
        if series:
            out['motion_stats'] = {
                'step': series['step'], 'median': round(series['med'], 3), 'sigma': round(series['sigma'], 3),
                'skipped': series['skipped'], 'regions': series['regions'],
                'z_max': max(r[2] for r in series['rows']),
                'z_top': sorted(series['rows'], key=lambda r: -r[2])[:10],
            }

        out['roi_high'] = await scan(pg, 'high')
        out['roi_low'] = await scan(pg, 'low')

        # 4) 토글 OFF → 기존 오디오 단독과 동일한지
        await pg.click('.tab[data-go="2"]')
        await pg.wait_for_timeout(150)
        await pg.click('.roi-head .switch')
        await wait_for(pg, "__fhc.state.roi.on===false")
        out['roi_off_again'] = await scan(pg, 'normal')
        a = [c['peak'] for c in out['audio_only']['clips']]
        b2 = [c['peak'] for c in out['roi_off_again']['clips']]
        out['off_matches_audio_only'] = (a == b2)
        out['off_basis_all_audio'] = all(c['basis'] == 'audio' for c in out['roi_off_again']['clips'])

        await pg.evaluate("window.scrollTo(0,0)")
        await pg.wait_for_timeout(300)
        await pg.screenshot(path=SHOT, full_page=True)
        out['screenshot'] = SHOT
        out['errors'] = errors
        await ctx.close()
        await b.close()
    srv.shutdown()
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
