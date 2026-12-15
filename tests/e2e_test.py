import asyncio, http.server, socketserver, threading, os, functools, json, sys, subprocess
from playwright.async_api import async_playwright

APP = os.environ.get('FHC_APP') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.environ.get('FHC_TEST', '/tmp/futsal-test')
SHOT_MOBILE = os.environ.get('FHC_SHOT_MOBILE', os.path.join(APP, 'preview-mobile.png'))
PORT = int(os.environ.get('FHC_PORT', '8812'))
Q1 = os.path.join(TEST, 'test_q1.mp4')
Q2 = os.path.join(TEST, 'test_q2.mp4')

EXPECT = {  # 파일 순서별 실제 피크 시각
    1: [18.0, 38.0],
    2: [12.0, 30.0],
}

results = {}


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def jstate(pg):
    return await pg.evaluate("JSON.parse(JSON.stringify({files: __fhc.state.files.map(f=>({id:f.id,name:f.name,dur:f.duration,size:f.size})), clips: __fhc.state.clips, pre: __fhc.state.pre, post: __fhc.state.post, busy: __fhc.state.busy}))")


async def wait_for(pg, expr, timeout=60000, step=150):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def run_flow(browser, label, vp, shot_path, out_video):
    ctx = await browser.new_context(viewport=vp, device_scale_factor=2 if vp['width'] < 600 else 1,
                                    is_mobile=vp['width'] < 600, has_touch=vp['width'] < 600)
    pg = await ctx.new_page()
    errors = []
    pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type in ("error",) else None)
    pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
    await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
    await pg.wait_for_timeout(400)

    log = {}
    log['dark_default'] = await pg.evaluate("document.documentElement.getAttribute('data-theme')!=='light'")

    # 1) 파일 2개 업로드
    await pg.set_input_files('#fileInput', [Q1, Q2])
    ok = await wait_for(pg, "window.__fhc && __fhc.state.files.length===2 && __fhc.state.files.every(f=>f.duration>0)")
    st = await jstate(pg)
    log['upload_ok'] = ok
    log['files'] = st['files']
    log['qselect_options'] = await pg.eval_on_selector_all('#qSelect option', "els=>els.map(e=>e.textContent)")
    log['quarter_cards'] = await pg.eval_on_selector_all('.qitem', "els=>els.map(e=>e.innerText.replace(/\\n/g,' | '))")

    # 순서 이동 ▲/▼ 테스트
    await pg.click('.qitem:first-child [data-act="down"]')
    await pg.wait_for_timeout(150)
    log['after_down'] = await pg.eval_on_selector_all('.qname', "els=>els.map(e=>e.textContent)")
    await pg.click('.qitem:nth-child(2) [data-act="up"]')
    await pg.wait_for_timeout(150)
    log['after_up'] = await pg.eval_on_selector_all('.qname', "els=>els.map(e=>e.textContent)")

    # 2) 여유 시간: 앞 3초 / 뒤 2초로 설정 (기본 10/5 검증 후 조정)
    log['default_pre_post'] = [await pg.inner_text('#preVal'), await pg.inner_text('#postVal')]
    await pg.click('[data-step="pre-5"]')
    await pg.click('[data-step="pre-1"]')
    await pg.click('[data-step="pre-1"]')
    await pg.click('[data-step="post-5"]')
    await pg.click('[data-step="post+1"]')
    await pg.click('[data-step="post+1"]')
    log['pre_post'] = [await pg.inner_text('#preVal'), await pg.inner_text('#postVal')]

    # 3) 자동 스캔
    await pg.click('#scanBtn')
    await pg.wait_for_timeout(300)
    log['scan_progress_text'] = await pg.inner_text('#scanLab')
    ok = await wait_for(pg, "window.__fhc && __fhc.state.busy===false && __fhc.state.clips.length>0", timeout=120000)
    st = await jstate(pg)
    log['scan_ok'] = ok
    log['clips'] = [{'q': c['fileId'], 'peak': round(c['peak'], 2), 'start': round(c['start'], 2),
                     'end': round(c['end'], 2), 'label': c['label'], 'strength': round(c['strength'], 2)}
                    for c in st['clips']]

    # 각 파일의 피크가 정확히 잡혔는지 검사 (파일 id 순 = 쿼터 순)
    file_order = [f['id'] for f in st['files']]
    for qidx, fid in enumerate(file_order, start=1):
        got = sorted(round(c['peak'], 2) for c in st['clips'] if c['fileId'] == fid and not c['manual'])
        want = EXPECT[qidx]
        log[f'q{qidx}_peaks_got'] = got
        log[f'q{qidx}_peaks_want'] = want
        log[f'q{qidx}_peak_ok'] = (len(got) == len(want)
                                   and all(abs(a - b) <= 3.5 for a, b in zip(got, want)))

    # 4) 미리보기 재생
    first = st['clips'][0]
    await pg.click('.clip:first-child [data-act="preview"]')
    await pg.wait_for_timeout(1200)
    pv = await pg.evaluate("(()=>{const v=document.getElementById('player');return {t:v.currentTime,paused:v.paused,src:!!v.src}})()")
    log['preview'] = {'clip_start': round(first['start'], 2), 'player_time': round(pv['t'], 2), 'playing': not pv['paused']}
    log['preview_in_range'] = first['start'] - 0.6 <= pv['t'] <= first['end']
    log['preview_badge'] = await pg.inner_text('#playerBadge')
    # 구간 끝에서 멈추는지
    stopped = await wait_for(pg, "document.getElementById('player').paused===true", timeout=15000)
    log['preview_stops_at_end'] = stopped

    # 5) ±2초 구간 미세 조정
    before = (await jstate(pg))['clips'][0]
    await pg.click('.clip:first-child [data-t="s+2"]')
    await pg.wait_for_timeout(120)
    mid = (await jstate(pg))['clips'][0]
    await pg.click('.clip:first-child [data-t="e-2"]')
    await pg.wait_for_timeout(120)
    after = (await jstate(pg))['clips'][0]
    log['trim'] = {'before': [round(before['start'], 2), round(before['end'], 2)],
                   'after_start_plus2': round(mid['start'], 2),
                   'after_end_minus2': round(after['end'], 2),
                   'start_delta': round(mid['start'] - before['start'], 2),
                   'end_delta': round(after['end'] - before['end'], 2)}

    # 6) 수동 추가 (현재 지점)
    await pg.evaluate("(()=>{const v=document.getElementById('player'); v.currentTime=25; return 1})()")
    await pg.wait_for_timeout(500)
    n_before = len((await jstate(pg))['clips'])
    await pg.click('#addHere')
    await pg.wait_for_timeout(250)
    st = await jstate(pg)
    manual = [c for c in st['clips'] if c['manual']]
    log['manual_add'] = {'count_before': n_before, 'count_after': len(st['clips']),
                         'clip': {'start': round(manual[0]['start'], 2), 'end': round(manual[0]['end'], 2)} if manual else None,
                         'label': manual[0]['label'] if manual else None}
    # 수동 클립 삭제 (개수 원복)
    idx = [i for i, c in enumerate(st['clips']) if c['manual']][0]
    await pg.click(f'.clip:nth-child({idx+1}) [data-act="del"]')
    await pg.wait_for_timeout(200)
    log['after_manual_delete'] = len((await jstate(pg))['clips'])

    # 7) 전체 해제 / 전체 선택
    await pg.click('#selNone')
    await pg.wait_for_timeout(150)
    log['selnone_included'] = sum(1 for c in (await jstate(pg))['clips'] if c['included'])
    await pg.click('#selAll')
    await pg.wait_for_timeout(150)
    log['selall_included'] = sum(1 for c in (await jstate(pg))['clips'] if c['included'])

    # 8) 내보내기
    pre_exp = await jstate(pg)
    total = sum(c['end'] - c['start'] for c in pre_exp['clips'] if c['included'])
    log['export_planned_sec'] = round(total, 2)
    await pg.click('#exportBtn')
    await pg.wait_for_timeout(800)
    log['export_progress_text'] = await pg.inner_text('#expLab')
    ok = await wait_for(pg, "!document.getElementById('resultBox').hidden", timeout=180000)
    log['export_ok'] = ok
    log['export_final_text'] = await pg.inner_text('#expLab')
    if not ok:
        log['errors'] = errors
        return log
    info = await pg.evaluate("""(async()=>{
        const src=document.getElementById('resultVideo').src;
        const b=await (await fetch(src)).blob();
        return {size:b.size,type:b.type,dur:document.getElementById('resultVideo').duration,
                rDur:document.getElementById('rDur').textContent,
                rSize:document.getElementById('rSize').textContent,
                rType:document.getElementById('rType').textContent};
    })()""")
    log['result'] = info
    log['result_not_empty'] = info['size'] > 1000
    log['result_playable'] = info['dur'] and info['dur'] > 0.5

    # 저장 버튼 → 실제 파일 다운로드
    try:
        async with pg.expect_download(timeout=20000) as dl:
            await pg.click('#saveBtn')
        d = await dl.value
        await d.save_as(out_video)
        log['download_ok'] = os.path.getsize(out_video) > 1000
    except Exception as e:
        log['download_ok'] = False
        log['download_err'] = str(e)

    await pg.evaluate("window.scrollTo(0,0)")
    await pg.wait_for_timeout(350)
    await pg.screenshot(path=shot_path, full_page=True)
    log['errors'] = errors
    await ctx.close()
    return log


async def main():
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=APP)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        desk = await run_flow(b, 'desktop', {'width': 1280, 'height': 800},
                              os.path.join(TEST, 'shot-desktop.png'),
                              os.path.join(TEST, 'out-desktop.mp4'))
        mob = await run_flow(b, 'mobile', {'width': 390, 'height': 844},
                             SHOT_MOBILE,
                             os.path.join(TEST, 'out-mobile.mp4'))
        await b.close()
    srv.shutdown()
    results['desktop'] = desk
    results['mobile'] = mob
    print(json.dumps(results, ensure_ascii=False, indent=2))

asyncio.run(main())
