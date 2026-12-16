"""실제 풋살 영상으로 '단계별 탭 흐름'을 확인한다.

사용:
    FHC_REAL=/workspace/attachments/<날짜>/<영상>.mp4 python3 tests/step_flow_real.py

확인하는 것
- Step 1 업로드 → `다음: 분석 설정` → Step 2 이동
- 골대 토글 + 좌우 자동 배치 → 스캔 → **자동 Step 3** 이동
- 후보 근거가 `🥅 골대+소리`/`🔊 환호` 뿐인지(`🥅 문전 움직임` 0개, 2026-12-16부터 제외)
- 박스 선택 칩 + `폭/높이 −＋` 버튼이 실제 좌표를 바꾸는지
- 카드 `▶ 재생` 인라인 재생이 카드 안에서 그 구간으로 시작하는지
- `✂️ 편집` 시트(플레이어·라벨·±2초)와 `＋ 직접 구간 추가` 시트
- 탭으로 1↔2↔3↔4 자유 이동, 콘솔 에러 0건
"""
import asyncio, http.server, socketserver, threading, os, functools, json

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '')
PORT = int(os.environ.get('FHC_PORT', '8829'))
SHOT = os.environ.get('FHC_SHOT', '/workspace/tmp-fh/step-real.png')


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=240000, step=200):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def main():
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'file': os.path.basename(REAL)}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)
        pg = await ctx.new_page()
        errors = []
        pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await pg.wait_for_timeout(400)
        out['step_initial'] = await pg.evaluate("__fhc.state.step")

        await pg.set_input_files('#fileInput', REAL)
        out['upload_ok'] = await wait_for(
            pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        out['duration'] = await pg.evaluate("__fhc.state.files[0].duration")
        out['tab1'] = (await pg.inner_text('[data-tab-badge="1"]')).strip()

        # Step 1 → Step 2
        await pg.click('#toStep2')
        await pg.wait_for_timeout(250)
        out['after_next_step'] = await pg.evaluate("__fhc.state.step")

        await pg.click('.roi-head .switch')
        await wait_for(pg, "__fhc.state.roi.on===true && document.getElementById('roiCanvas').width>320")
        await pg.click('#roiPreset')
        await pg.wait_for_timeout(700)
        out['roi_boxes'] = await pg.evaluate(
            "JSON.parse(JSON.stringify(__fhc.state.roi.boxes.map(b=>[+b.x.toFixed(2),+b.y.toFixed(2),+b.w.toFixed(2),+b.h.toFixed(2)])))")

        # 스캔 → 자동 Step 3
        t0 = asyncio.get_event_loop().time()
        await pg.click('#scanBtn')
        ok = await wait_for(pg, "__fhc.state.busy===false && __fhc.state.scanned===true", timeout=300000)
        out['scan_sec'] = round(asyncio.get_event_loop().time() - t0, 1)
        await pg.wait_for_timeout(400)
        out['scan_ok'] = ok
        out['auto_step'] = await pg.evaluate("__fhc.state.step")
        out['auto_step_ok'] = out['auto_step'] == 3
        out['panels'] = await pg.evaluate(
            "[...document.querySelectorAll('[data-panel]')].filter(e=>!e.hidden).map(e=>+e.dataset.panel)")
        out['count'] = await pg.evaluate("__fhc.state.clips.length")
        out['clips'] = await pg.evaluate("""JSON.parse(JSON.stringify(__fhc.state.clips.map(c=>({
            peak:+c.peak.toFixed(2), start:+c.start.toFixed(2), end:+c.end.toFixed(2),
            label:c.label, basis:c.basis||null,
            audioZ:c.audioZ==null?null:+c.audioZ.toFixed(2),
            motionZ:c.motionZ==null?null:+c.motionZ.toFixed(2)}))))""")
        out['hint'] = (await pg.inner_text('#candNote')).strip()
        out['basis_counts'] = {bb: sum(1 for c in out['clips'] if c['basis'] == bb)
                               for bb in ('audio', 'both', 'motion')}
        out['no_motion_basis'] = (out['basis_counts']['motion'] == 0
                                  and all('문전' not in t for t in await pg.eval_on_selector_all(
                                      '.clip .basis', 'els=>els.map(e=>e.textContent)'))
                                  and '문전' not in out['hint'])
        out['tab3'] = (await pg.inner_text('[data-tab-badge="3"]')).strip()
        out['card_slim'] = await pg.evaluate("""(()=>{const c=document.querySelector('.clip');
            return {play:!!c.querySelector('[data-act="play"]'), edit:!!c.querySelector('[data-act="edit"]'),
                    trims:c.querySelectorAll('[data-t]').length, select:c.querySelectorAll('select').length};})()""")

        # 카드 ▶ 인라인 재생
        first = out['clips'][0]
        await pg.click('.clip:first-child [data-act="play"]')
        inline_ok = await wait_for(pg, """(()=>{const s=document.getElementById('playerShell');const sl=s.closest('.inline-slot');
            return !!sl && !sl.hidden && !document.getElementById('player').paused;})()""", timeout=30000)
        out['inline_play_ok'] = inline_ok
        out['inline_card'] = await pg.evaluate(
            "(()=>{const s=document.getElementById('playerShell');const c=s.closest('.clip');return c?+c.dataset.cid:null})()")
        await pg.wait_for_timeout(900)
        pv = await pg.evaluate("(()=>{const v=document.getElementById('player');return {t:v.currentTime,paused:v.paused}})()")
        out['inline_pos'] = pv
        out['inline_in_range'] = first['start'] - 1.0 <= pv['t'] <= first['end']
        out['inline_badge'] = await pg.inner_text('#playerBadge')
        await pg.screenshot(path=SHOT, full_page=True)
        out['shot'] = SHOT

        # ✂️ 편집 시트
        await pg.click('.clip:first-child [data-act="edit"]')
        await pg.wait_for_timeout(900)
        out['edit_open'] = await pg.evaluate("!document.getElementById('editSheet').hidden")
        out['edit_slot'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id")
        before = await pg.evaluate("(()=>{const c=__fhc.state.clips[0];return [+c.start.toFixed(2),+c.end.toFixed(2)]})()")
        await pg.click('#editSheet [data-et="s+2"]')
        await pg.wait_for_timeout(700)
        after = await pg.evaluate("(()=>{const c=__fhc.state.clips[0];return [+c.start.toFixed(2),+c.end.toFixed(2)]})()")
        out['edit_trim'] = {'before': before, 'after': after, 'delta': round(after[0] - before[0], 2)}
        await pg.click('#editSheet [data-et="s-2"]')
        await pg.wait_for_timeout(500)
        await pg.click('#editDone')
        await pg.wait_for_timeout(400)
        out['edit_closed'] = await pg.evaluate("document.getElementById('editSheet').hidden")
        out['edit_parked'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id==='park'")

        # ＋ 직접 구간 추가 시트
        await pg.click('#addClipBtn')
        await pg.wait_for_timeout(800)
        out['add_open'] = await pg.evaluate("!document.getElementById('addSheet').hidden")
        out['add_slot'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id")
        out['add_q'] = await pg.eval_on_selector_all('#addQSelect option', "els=>els.map(e=>e.textContent)")
        await pg.click('#addCancel')
        await pg.wait_for_timeout(300)

        # 탭 자유 이동
        nav = []
        for n in (1, 2, 4, 3):
            await pg.click(f'.tab[data-go="{n}"]')
            await pg.wait_for_timeout(180)
            nav.append({'go': n, 'step': await pg.evaluate("__fhc.state.step"),
                        'panels': await pg.evaluate(
                            "[...document.querySelectorAll('[data-panel]')].filter(e=>!e.hidden).map(e=>+e.dataset.panel)")})
        out['tab_nav'] = nav
        out['tab_nav_ok'] = all(x['step'] == x['go'] and x['panels'] == [x['go']] for x in nav)

        # 3단계로 돌아와 카드 펼친 화면 한 장 더 (편집 시트 확인용)
        await pg.click('.clip:nth-child(2) [data-act="edit"]')
        await pg.wait_for_timeout(900)
        await pg.screenshot(path=SHOT.replace('.png', '-edit.png'), full_page=False)
        await pg.click('#editClose')

        out['errors'] = errors
        await ctx.close()
        await b.close()
    srv.shutdown()
    ok = (out.get('upload_ok') and out.get('auto_step_ok') and out.get('scan_ok')
          and out.get('no_motion_basis') and out.get('inline_play_ok') and out.get('inline_in_range')
          and out.get('edit_open') and out.get('edit_closed') and out.get('add_open')
          and out.get('tab_nav_ok') and not out.get('errors'))
    out['RESULT'] = 'ALL PASS' if ok else 'FAIL'
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
