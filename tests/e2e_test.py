"""단계별 탭 UI(1.영상 → 2.분석 → 3.후보 → 4.합치기) 전체 흐름 E2E 테스트.

검증하는 것
- 상단 탭 4개 + 한 번에 한 단계만 보이는지, 탭으로 자유롭게 오갈 수 있는지
- Step 1 업로드 → `다음: 분석 설정` → Step 2
- Step 2 스캔(골대 ROI 결합 / 토글 OFF) → 완료 후 **자동으로 Step 3**
- Step 3 후보 카드가 슬림한지(재생·편집만) + 카드 안 인라인 재생(구간 끝에서 정지)
- `✂️ 편집` 별도 시트(±2초·라벨·삭제) / `＋ 직접 구간 추가` 시트
- Step 4 합치기(MP4 생성, 연속 2회), 콘솔 에러 0건

사용:
    python3 tests/make_test_videos.py --out /workspace/tmp-fh/case   (FHC_OUT 환경변수)
    python3 tests/e2e_test.py > /tmp/result.json
    python3 tests/summarize.py /tmp/result.json
"""
import asyncio, http.server, socketserver, threading, os, functools, json, sys
from playwright.async_api import async_playwright

APP = os.environ.get('FHC_APP') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.environ.get('FHC_TEST', '/tmp/futsal-test')
SHOT_MOBILE = os.environ.get('FHC_SHOT_MOBILE', os.path.join(TEST, 'shot-mobile.png'))
SHOT_DESKTOP = os.environ.get('FHC_SHOT_DESKTOP', os.path.join(TEST, 'shot-desktop.png'))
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
    return await pg.evaluate("JSON.parse(JSON.stringify({files: __fhc.state.files.map(f=>({id:f.id,name:f.name,dur:f.duration,size:f.size})), clips: __fhc.state.clips, pre: __fhc.state.pre, post: __fhc.state.post, busy: __fhc.state.busy, step: __fhc.state.step, roi: {on: __fhc.state.roi.on, boxes: __fhc.state.roi.boxes}}))")


async def wait_for(pg, expr, timeout=60000, step=150):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def step_of(pg):
    return await pg.evaluate("__fhc.state.step")


async def visible_panels(pg):
    return await pg.evaluate(
        "[...document.querySelectorAll('[data-panel]')].filter(e=>!e.hidden).map(e=>+e.dataset.panel)")


async def roi_boxes(pg):
    return await pg.evaluate("JSON.parse(JSON.stringify(__fhc.state.roi.boxes.map(b=>({x:+b.x.toFixed(3),y:+b.y.toFixed(3),w:+b.w.toFixed(3),h:+b.h.toFixed(3)}))))")


async def canvas_pt(pg, nx, ny):
    b = await pg.locator('#roiCanvas').bounding_box()
    return b['x'] + nx * b['width'], b['y'] + ny * b['height']


async def roi_drag(pg, a, b):
    await pg.locator('#roiCanvas').scroll_into_view_if_needed()
    await pg.wait_for_timeout(80)
    x1, y1 = await canvas_pt(pg, a[0], a[1])
    x2, y2 = await canvas_pt(pg, b[0], b[1])
    await pg.mouse.move(x1, y1)
    await pg.mouse.down()
    await pg.mouse.move((x1 + x2) / 2, (y1 + y2) / 2, steps=5)
    await pg.mouse.move(x2, y2, steps=5)
    await pg.mouse.up()
    await pg.wait_for_timeout(180)


async def goto_step(pg, n):
    await pg.click(f'.tab[data-go="{n}"]')
    await pg.wait_for_timeout(180)


async def scan(pg):
    """2단계로 가서 스캔하고, 끝나면 자동으로 3단계가 되는지까지 확인."""
    await goto_step(pg, 2)
    await pg.click('#scanBtn')
    ok = await wait_for(pg, "__fhc.state.busy===false && __fhc.state.scanned===true", timeout=180000)
    await pg.wait_for_timeout(250)
    return {'ok': ok, 'step': await step_of(pg), 'panels': await visible_panels(pg)}


async def run_flow(browser, label, vp, shot_path, out_video):
    ctx = await browser.new_context(viewport=vp, device_scale_factor=2 if vp['width'] < 600 else 1,
                                    is_mobile=vp['width'] < 600, has_touch=vp['width'] < 600)
    pg = await ctx.new_page()
    # 웹폰트(Google Fonts)는 오프라인 테스트 환경에서 닿지 않는다 — 빈 CSS로 대신 응답해
    # 네트워크 실패가 콘솔 에러로 잡히지 않게 한다(폰트가 없으면 시스템 글꼴로 대체됨)
    await ctx.route("**://fonts.googleapis.com/**",
                    lambda r: r.fulfill(status=200, content_type="text/css", body=""))
    await ctx.route("**://fonts.gstatic.com/**", lambda r: r.fulfill(status=204, body=""))
    errors = []
    pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type in ("error",) else None)
    pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
    await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
    # 2026-12-17부터 처음 쓰는 사람은 골대 박스가 켜진 채 시작한다(goal_mode_check.py 가 확인).
    # 이 흐름은 '박스 꺼짐 → 켜고 그리기'부터 보므로 꺼진 빈 상태를 저장해 두고 다시 연다
    await pg.evaluate("localStorage.setItem('fhc_roi_v1', JSON.stringify({on:false, boxes:[]}))")
    await pg.reload()
    await pg.wait_for_timeout(400)

    log = {}
    log['dark_default'] = await pg.evaluate("document.documentElement.getAttribute('data-theme')!=='light'")
    log['tabs'] = await pg.eval_on_selector_all('.tab', "els=>els.map(e=>e.innerText.replace(/\\n/g,' ').trim())")
    log['step_initial'] = await step_of(pg)
    log['panels_initial'] = await visible_panels(pg)
    log['step1_next_disabled'] = await pg.evaluate("document.getElementById('toStep2').disabled")

    # ---------- Step 1: 업로드 ----------
    await pg.set_input_files('#fileInput', [Q1, Q2])
    ok = await wait_for(pg, "window.__fhc && __fhc.state.files.length===2 && __fhc.state.files.every(f=>f.duration>0)")
    st = await jstate(pg)
    log['upload_ok'] = ok
    log['files'] = st['files']
    log['quarter_cards'] = await pg.eval_on_selector_all('.qitem', "els=>els.map(e=>e.innerText.replace(/\\n/g,' | '))")
    log['tab1_badge'] = (await pg.inner_text('[data-tab-badge="1"]')).strip()
    log['step1_next_enabled'] = not await pg.evaluate("document.getElementById('toStep2').disabled")

    # 순서 이동 ▲/▼
    await pg.click('.qitem:first-child [data-act="down"]')
    await pg.wait_for_timeout(150)
    log['after_down'] = await pg.eval_on_selector_all('.qname', "els=>els.map(e=>e.textContent)")
    await pg.click('.qitem:nth-child(2) [data-act="up"]')
    await pg.wait_for_timeout(150)
    log['after_up'] = await pg.eval_on_selector_all('.qname', "els=>els.map(e=>e.textContent)")

    # ---------- Step 1 → Step 2 ----------
    await pg.click('#toStep2')
    await pg.wait_for_timeout(250)
    log['after_next_step'] = await step_of(pg)
    log['after_next_panels'] = await visible_panels(pg)
    log['step1_to_step2_ok'] = (log['after_next_step'] == 2 and log['after_next_panels'] == [2])

    # 여유 시간: 앞 3초 / 뒤 2초
    log['default_pre_post'] = [await pg.inner_text('#preVal'), await pg.inner_text('#postVal')]
    await pg.click('[data-step="pre-5"]')
    await pg.click('[data-step="pre-1"]')
    await pg.click('[data-step="pre-1"]')
    await pg.click('[data-step="post-5"]')
    await pg.click('[data-step="post+1"]')
    await pg.click('[data-step="post+1"]')
    log['pre_post'] = [await pg.inner_text('#preVal'), await pg.inner_text('#postVal')]

    # 골대·센터 박스 (2026-12-18 박스 옮기기 개선): 토글 ON → 칩으로 슬롯 고르고 탭해서 놓기 → 빈 곳에서 끌어 옮기기
    #   → 다른 박스 탭하면 고르기 → '선택한 박스 지우기' → 자동 배치(골대 둘 + 센터)
    log['roi_off_label'] = (await pg.inner_text('#scanBtn')).strip()
    await pg.click('.roi-head .switch')
    log['roi_on'] = await wait_for(
        pg, "__fhc.state.roi.on===true && document.getElementById('roiCanvas').width>320 && !document.getElementById('roiStage').hidden")
    log['roi_canvas_size'] = await pg.evaluate(
        "(()=>{const c=document.getElementById('roiCanvas');return [c.width,c.height]})()")

    async def tap(nx, ny):
        await pg.locator('#roiCanvas').scroll_into_view_if_needed()
        await pg.wait_for_timeout(60)
        x, y = await canvas_pt(pg, nx, ny)
        await pg.mouse.click(x, y)
        await pg.wait_for_timeout(150)

    async def center_box():
        return await pg.evaluate("__fhc.state.roi.center ? (({x,y,w,h})=>({x:+x.toFixed(3),y:+y.toFixed(3),w:+w.toFixed(3),h:+h.toFixed(3)}))(__fhc.state.roi.center) : null")

    await pg.click('#roiPick [data-roi-box="0"]')
    await tap(0.12, 0.57)                        # 1번 골대를 그 자리에
    await pg.click('#roiPick [data-roi-box="1"]')
    await tap(0.89, 0.57)                        # 2번 골대를 그 자리에
    await pg.click('#roiPick [data-roi-box="2"]')
    await tap(0.5, 0.5)                          # 센터
    log['roi_placed'] = {'boxes': await roi_boxes(pg), 'center': await center_box()}
    pb, pc = log['roi_placed']['boxes'], log['roi_placed']['center']
    placed_ok = (len(pb) == 2 and abs(pb[0]['x'] + pb[0]['w'] / 2 - 0.12) < 0.02
                 and abs(pb[1]['x'] + pb[1]['w'] / 2 - 0.89) < 0.02 and pc is not None
                 and abs(pc['x'] + pc['w'] / 2 - 0.5) < 0.02 and abs(pc['y'] + pc['h'] / 2 - 0.5) < 0.02)

    # 1번 골대를 고르고, 박스 밖 빈 곳(아래쪽)에서 끌어도 박스가 같은 만큼 따라온다
    await pg.click('#roiPick [data-roi-box="0"]')
    before = (await roi_boxes(pg))[0]
    await roi_drag(pg, (0.5, 0.92), (0.55, 0.87))
    after = await roi_boxes(pg)
    log['roi_move'] = {'before': before, 'after': after[0], 'n': len(after)}
    moved_ok = (len(after) == 2 and abs(after[0]['x'] - (before['x'] + 0.05)) < 0.01
                and abs(after[0]['y'] - (before['y'] - 0.05)) < 0.01 and after[0]['w'] == before['w'])
    # 2번 골대를 탭하면(끌지 않음) 2번이 선택되고 아무것도 움직이지 않는다
    b1 = after[1]
    await tap(b1['x'] + b1['w'] / 2, b1['y'] + b1['h'] / 2)
    log['roi_tap_select'] = {'active': await pg.evaluate("__fhc.state.roi.active"), 'boxes': await roi_boxes(pg)}
    select_ok = log['roi_tap_select']['active'] == 1 and log['roi_tap_select']['boxes'] == after
    log['roi_drag_ok'] = placed_ok and moved_ok and select_ok

    # 센터를 골라 '선택한 박스 지우기'
    await pg.click('#roiPick [data-roi-box="2"]')
    await pg.click('#roiDel')
    await pg.wait_for_timeout(200)
    log['roi_after_delete'] = {'boxes': await roi_boxes(pg), 'center': await center_box()}
    log['roi_delete_ok'] = log['roi_after_delete']['center'] is None and len(log['roi_after_delete']['boxes']) == 2
    await pg.click('#roiPreset')
    await pg.wait_for_timeout(500)
    log['roi_preset'] = {'boxes': await roi_boxes(pg), 'center': await center_box()}
    rp = log['roi_preset']['boxes']
    log['roi_preset_ok'] = (len(rp) == 2 and abs(rp[0]['x']) < 0.01 and abs(rp[1]['x'] - 0.8) < 0.01
                            and log['roi_preset']['center'] is not None)
    log['roi_hint'] = await pg.inner_text('#roiHint')
    log['roi_on_label'] = (await pg.inner_text('#scanBtn')).strip()

    # 박스 선택 칩 + 폭/높이 슬라이더 (2026-12-17 버튼 → 슬라이더) — 2번 골대를 골라 폭을 넓히고 높이를 줄인다
    log['roi_pick'] = await pg.evaluate("""(() => {
        const chips = [...document.querySelectorAll('#roiPick .roi-chip')];
        return {shown: !document.getElementById('roiPick').hidden && !document.getElementById('roiNudge').hidden,
                m: chips.map(e => e.textContent.trim()), on: chips.map(e => e.classList.contains('on')),
                nudge: [...document.querySelectorAll('#roiNudge input[type=range]')].map(e => e.id)};
    })()""")
    async def slide(dim, pct):
        await pg.evaluate("""([dim, pct]) => {
            const i = document.getElementById(dim === 'h' ? 'roiH' : 'roiW');
            i.value = String(+i.value + pct);
            i.dispatchEvent(new Event('input', {bubbles: true}));
            i.dispatchEvent(new Event('change', {bubbles: true}));
        }""", [dim, pct])
    before_resize = await roi_boxes(pg)
    await pg.click('#roiPick [data-roi-box="1"]')
    await pg.wait_for_timeout(150)
    log['roi_active_after_chip'] = await pg.evaluate("__fhc.state.roi.active")
    await slide('w', 2.5)
    await slide('h', -2.5)
    await pg.wait_for_timeout(200)
    after_resize = await roi_boxes(pg)
    log['roi_resize'] = {'before': before_resize, 'after': after_resize}
    log['roi_resize_ok'] = (log['roi_pick']['shown']
                            and log['roi_pick']['m'] == ['1번 골대', '2번 골대', '센터']
                            and log['roi_pick']['nudge'] == ['roiW', 'roiH']
                            and log['roi_active_after_chip'] == 1
                            and abs(after_resize[1]['w'] - (before_resize[1]['w'] + 0.025)) < 0.003
                            and abs(after_resize[1]['h'] - (before_resize[1]['h'] - 0.025)) < 0.003
                            and after_resize[0] == before_resize[0])
    # 원래 박스로 되돌려 두고 스캔
    await slide('w', -2.5)
    await slide('h', 2.5)
    await pg.wait_for_timeout(200)
    log['roi_boxes_restored'] = await roi_boxes(pg)
    log['roi_restore_ok'] = log['roi_boxes_restored'] == before_resize

    # ---------- Step 2 → 자동 Step 3 ----------
    sc = await scan(pg)
    log['scan_ok'] = sc['ok']
    log['auto_step_after_scan'] = sc['step']
    log['auto_step_ok'] = (sc['step'] == 3 and sc['panels'] == [3])
    st = await jstate(pg)
    log['clips'] = [{'q': c['fileId'], 'peak': round(c['peak'], 2), 'start': round(c['start'], 2),
                     'end': round(c['end'], 2), 'label': c['label'], 'strength': round(c['strength'], 2),
                     'basis': c.get('basis'), 'motionZ': None if c.get('motionZ') is None else round(c['motionZ'], 2)}
                    for c in st['clips']]
    log['basis_counts'] = {b: sum(1 for c in log['clips'] if c['basis'] == b) for b in ('audio', 'both', 'motion')}
    log['clip_badges_dom'] = await pg.eval_on_selector_all('.clip .basis', "els=>els.map(e=>e.textContent)")
    # 🥅 문전 움직임(움직임 단독)은 2026-12-16부터 쓰지 않는다 — 소리 없는 후보가 0개인지
    log['no_motion_basis'] = (log['basis_counts']['motion'] == 0
                              and all('문전' not in t for t in log['clip_badges_dom'])
                              and '문전' not in (await pg.inner_text('#candNote')))
    log['cand_note'] = (await pg.inner_text('#candNote')).strip()
    log['tab3_badge'] = (await pg.inner_text('[data-tab-badge="3"]')).strip()
    log['tab2_badge'] = (await pg.inner_text('[data-tab-badge="2"]')).strip()

    file_order = [f['id'] for f in st['files']]
    for qidx, fid in enumerate(file_order, start=1):
        got = sorted(round(c['peak'], 2) for c in st['clips'] if c['fileId'] == fid and not c['manual'])
        want = EXPECT[qidx]
        log[f'q{qidx}_peaks_got'] = got
        log[f'q{qidx}_peaks_want'] = want
        log[f'q{qidx}_peak_ok'] = (len(got) == len(want)
                                   and all(abs(a - b) <= 3.5 for a, b in zip(got, want)))

    # ---------- 골대 토글 OFF 회귀: 소리 단독 결과로 정확히 돌아가는지 ----------
    await goto_step(pg, 2)
    await pg.click('.roi-head .switch')
    await wait_for(pg, "__fhc.state.roi.on===false")
    sc_off = await scan(pg)
    off_st = await jstate(pg)
    log['off_scan_ok'] = sc_off['ok'] and sc_off['step'] == 3
    log['off_peaks'] = sorted(round(c['peak'], 2) for c in off_st['clips'] if not c['manual'])
    log['off_peaks_match'] = (log['off_peaks']
                              == sorted(round(c['peak'], 2) for c in st['clips'] if not c['manual']))
    log['off_all_audio_basis'] = all((c.get('basis') == 'audio') for c in off_st['clips'])
    log['off_motion_z_none'] = all(c.get('motionZ') is None for c in off_st['clips'])
    # 다시 ON → 결합 분석으로 복귀
    await goto_step(pg, 2)
    await pg.click('.roi-head .switch')
    await wait_for(pg, "__fhc.state.roi.on===true")
    sc2 = await scan(pg)
    log['roi_back_on_ok'] = sc2['ok'] and sc2['step'] == 3
    st = await jstate(pg)
    log['roi_back_on_clips'] = len(st['clips'])

    # 슬림 카드 확인 (재생·편집만, ±2/±5·삭제·라벨 select 없음)
    log['card_slim'] = await pg.evaluate("""(()=>{const c=document.querySelector('.clip');
        return {play:!!c.querySelector('[data-act="play"]'), edit:!!c.querySelector('[data-act="edit"]'),
                trims:c.querySelectorAll('[data-t]').length, select:c.querySelectorAll('select').length,
                del:c.querySelectorAll('[data-act="del"]').length};})()""")
    log['card_slim_ok'] = (log['card_slim']['play'] and log['card_slim']['edit']
                           and log['card_slim']['trims'] == 0 and log['card_slim']['select'] == 0
                           and log['card_slim']['del'] == 0)

    # ---------- Step 3: 카드 안 인라인 재생 ----------
    first = st['clips'][0]
    await pg.click('.clip:first-child [data-act="play"]')
    ok = await wait_for(pg, """(()=>{const s=document.getElementById('playerShell');const sl=s.closest('.inline-slot');
        return !!sl && !sl.hidden && !document.getElementById('player').paused;})()""", timeout=20000)
    log['inline_play_ok'] = ok
    log['inline_card'] = await pg.evaluate("(()=>{const s=document.getElementById('playerShell');const c=s.closest('.clip');return c?+c.dataset.cid:null})()")
    log['inline_card_ok'] = (log['inline_card'] == first['id'])
    await pg.wait_for_timeout(700)
    pv = await pg.evaluate("(()=>{const v=document.getElementById('player');return {t:v.currentTime,paused:v.paused}})()")
    log['inline'] = {'clip_start': round(first['start'], 2), 'player_time': round(pv['t'], 2), 'playing': not pv['paused']}
    log['inline_in_range'] = first['start'] - 0.8 <= pv['t'] <= first['end']
    log['inline_badge'] = await pg.inner_text('#playerBadge')
    # 같은 카드 ▶ 다시 → 닫힘
    await pg.click('.clip:first-child [data-act="play"]')
    await pg.wait_for_timeout(400)
    log['inline_closed'] = await pg.evaluate(
        "(()=>{const s=document.getElementById('playerShell');const sl=s.closest('.inline-slot');return s.parentElement.id==='park' && (!sl || sl.hidden);})()")
    # 다시 재생 → 구간 끝에서 정지
    await pg.click('.clip:first-child [data-act="play"]')
    stopped = await wait_for(pg, "document.getElementById('player').paused===true", timeout=25000)
    log['inline_stops_at_end'] = stopped

    # ---------- Step 3: ✂️ 별도 편집 화면 (2번째 카드) ----------
    await pg.click('.clip:nth-child(2) [data-act="edit"]')
    await pg.wait_for_timeout(700)
    log['edit_open'] = await pg.evaluate("!document.getElementById('editSheet').hidden")
    log['edit_shell_slot'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id")
    log['edit_title'] = await pg.inner_text('#editTitle')
    before = (await jstate(pg))['clips'][1]
    await pg.click('#editSheet [data-et="s+2"]')
    await pg.wait_for_timeout(500)
    mid = (await jstate(pg))['clips'][1]
    await pg.click('#editSheet [data-et="e-2"]')
    await pg.wait_for_timeout(500)
    after = (await jstate(pg))['clips'][1]
    log['edit_trim'] = {'before': [round(before['start'], 2), round(before['end'], 2)],
                        'after_start_plus2': round(mid['start'], 2),
                        'after_end_minus2': round(after['end'], 2),
                        'start_delta': round(mid['start'] - before['start'], 2),
                        'end_delta': round(after['end'] - before['end'], 2)}
    log['edit_trim_ok'] = (abs(log['edit_trim']['start_delta'] - 2.0) < 0.01
                           and abs(log['edit_trim']['end_delta'] + 2.0) < 0.01)
    log['edit_len_text'] = await pg.inner_text('#editLen')
    await pg.click('#editLabels [data-label="⚽ 골"]')
    await pg.wait_for_timeout(250)
    log['edit_label_state'] = (await jstate(pg))['clips'][1]['label']
    log['edit_label_on'] = await pg.eval_on_selector_all('#editLabels .lab-btn.on', "els=>els.map(e=>e.dataset.label)")
    log['edit_label_ok'] = (log['edit_label_state'] == '⚽ 골' and log['edit_label_on'] == ['⚽ 골'])
    await pg.click('#editDone')
    await pg.wait_for_timeout(400)
    log['edit_closed'] = await pg.evaluate("document.getElementById('editSheet').hidden")
    log['edit_parked'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id==='park'")
    log['card_label_after_edit'] = await pg.eval_on_selector('.clip:nth-child(2) .lab-chip', 'e=>e.textContent')

    # ---------- Step 3: ＋ 직접 구간 추가 ----------
    # 먼저 Step 1 쿼터 카드 ▶ 로도 같은 시트가 그 쿼터로 열리는지
    await goto_step(pg, 1)
    await pg.click('.qitem:first-child [data-act="play"]')
    await pg.wait_for_timeout(600)
    log['quarter_play_sheet'] = await pg.evaluate("!document.getElementById('addSheet').hidden")
    log['quarter_play_q'] = await pg.evaluate("document.getElementById('addQSelect').value")
    log['quarter_play_ok'] = (log['quarter_play_sheet']
                              and log['quarter_play_q'] == str(st['files'][0]['id']))
    await pg.click('#addCancel')
    await pg.wait_for_timeout(300)
    await goto_step(pg, 3)

    await pg.click('#addClipBtn')
    await pg.wait_for_timeout(700)
    log['add_open'] = await pg.evaluate("!document.getElementById('addSheet').hidden")
    log['add_shell_slot'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id")
    log['add_q_select'] = await pg.eval_on_selector_all('#addQSelect option', "els=>els.map(e=>e.textContent)")
    await pg.evaluate("(()=>{const v=document.getElementById('player'); v.currentTime=25; return 1})()")
    await pg.wait_for_timeout(700)
    n_before = len((await jstate(pg))['clips'])
    await pg.click('#addHere')
    await pg.wait_for_timeout(500)
    st = await jstate(pg)
    manual = [c for c in st['clips'] if c['manual']]
    log['add_result'] = {'count_before': n_before, 'count_after': len(st['clips']),
                         'clip': {'start': round(manual[0]['start'], 2), 'end': round(manual[0]['end'], 2)} if manual else None,
                         'label': manual[0]['label'] if manual else None}
    log['add_sheet_closed'] = await pg.evaluate("document.getElementById('addSheet').hidden")
    log['add_step'] = await step_of(pg)
    log['add_ok'] = (len(st['clips']) == n_before + 1 and bool(manual)
                     and abs(manual[0]['start'] - 22) < 2.0 and log['add_sheet_closed'] and log['add_step'] == 3)

    # 수동 클립 삭제 (편집 시트 🗑)
    idx = [i for i, c in enumerate(st['clips']) if c['manual']][0]
    await pg.click(f'.clip:nth-child({idx+1}) [data-act="edit"]')
    await pg.wait_for_timeout(600)
    await pg.click('#editDelete')
    await pg.wait_for_timeout(500)
    log['after_manual_delete'] = len((await jstate(pg))['clips'])
    log['edit_delete_closed'] = await pg.evaluate("document.getElementById('editSheet').hidden")
    log['edit_delete_ok'] = (log['after_manual_delete'] == n_before and log['edit_delete_closed'])

    # ---------- 상단 탭 자유 이동 ----------
    nav = []
    for n in (1, 4, 2, 3):
        await goto_step(pg, n)
        nav.append({'go': n, 'step': await step_of(pg), 'panels': await visible_panels(pg)})
    log['tab_nav'] = nav
    log['tab_nav_ok'] = all(x['step'] == x['go'] and x['panels'] == [x['go']] for x in nav)

    # ---------- Step 4: 합치기 (연속 2회) ----------
    await pg.click('#toStep4')
    await pg.wait_for_timeout(250)
    log['to_step4'] = await step_of(pg)
    log['to_step4_ok'] = (log['to_step4'] == 4)
    pre_exp = await jstate(pg)
    total = sum(c['end'] - c['start'] for c in pre_exp['clips'] if c['included'])
    log['export_planned_sec'] = round(total, 2)
    log['export_summary'] = [(await pg.inner_text('#expSel')).strip(), (await pg.inner_text('#expDur')).strip()]
    await pg.click('#exportBtn')
    await pg.wait_for_timeout(800)
    log['export_progress_text'] = await pg.inner_text('#expLab')
    log['export_shell_slot'] = await pg.evaluate("document.getElementById('playerShell').parentElement.id")
    ok = await wait_for(pg, "!document.getElementById('resultBox').hidden", timeout=240000)
    log['export_ok'] = ok
    log['export_final_text'] = await pg.inner_text('#expLab')
    if not ok:
        log['errors'] = errors
        await ctx.close()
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
    log['result_playable'] = bool(info['dur']) and info['dur'] > 0.5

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

    # 연속 2회 합치기 — 인라인 재생/편집을 거친 뒤에도 오디오 바인딩이 깨지지 않는지
    await pg.click('#exportBtn')
    await pg.wait_for_timeout(900)
    log['result_hidden_during_2nd'] = await pg.evaluate("document.getElementById('resultBox').hidden")
    ok2 = await wait_for(pg, "!document.getElementById('resultBox').hidden", timeout=240000)
    log['export2_ok'] = ok2
    info2 = await pg.evaluate("""(async()=>{
        const src=document.getElementById('resultVideo').src;
        const b=await (await fetch(src)).blob();
        return {size:b.size,type:b.type,dur:document.getElementById('resultVideo').duration};
    })()""")
    log['result2'] = info2
    log['result2_ok'] = (bool(info2['dur']) and info2['dur'] > 0.5 and info2['size'] > 1000)

    # ---------- 대표 화면: Step 3 + 카드 안 인라인 재생 ----------
    await goto_step(pg, 3)
    await pg.click('.clip:first-child [data-act="play"]')
    await pg.wait_for_timeout(3200)  # 토스트가 사라진 뒤
    await pg.screenshot(path=shot_path, full_page=True)
    log['shot'] = shot_path

    log['errors'] = errors
    await ctx.close()
    return log


async def main():
    # FHC_VIEW=desktop|mobile 로 한 화면만 돌릴 수 있다(느린 CI에서 300초 제한을 나눠 쓰려고). 기본은 둘 다.
    view = os.environ.get('FHC_VIEW', 'both')
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=APP)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        if view in ('both', 'desktop'):
            desk = await run_flow(b, 'desktop', {'width': 1280, 'height': 800},
                                  SHOT_DESKTOP,
                                  os.path.join(TEST, 'out-desktop.mp4'))
            results['desktop'] = desk
        if view in ('both', 'mobile'):
            mob = await run_flow(b, 'mobile', {'width': 390, 'height': 844},
                                 SHOT_MOBILE,
                                 os.path.join(TEST, 'out-mobile.mp4'))
            results['mobile'] = mob
        await b.close()
    srv.shutdown()
    print(json.dumps(results, ensure_ascii=False, indent=2))

asyncio.run(main())
