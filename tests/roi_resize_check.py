"""골대·센터 박스 선택 칩 + 폭·높이 슬라이더 + 박스 옮기기(화면 어디서나 끌기·탭으로 놓기)를 모바일(390×844)에서 점검한다.

2026-12-16 사용자 피드백: "박스를 모션으로 조정하는게 힘드니까 +/- 버튼으로 늘리고 줄일수 있게".
확인하는 것
- `좌우 골대 자동 배치` 후 `1번 박스` / `2번 박스` 칩이 뜨고 선택이 바뀌는지
- `폭 +` / `높이 +` 한 번에 0.025(2.5%p)씩, 중심을 기준으로 늘고 x·y가 따라 움직이는지
- 캔버스 오버레이가 실제로 다시 그려지는지(픽셀 비교) — 상태 좌표만 바뀌고 그림이 그대로인 경우를 잡는다
- 최소 0.04 · 최대 0.80 · 화면 경계(0~1) 안으로 clamp 되는지
- 박스를 탭하면 선택 전환, 끌면 이동, 새로 그리기·초기화가 그대로인지
- 390px 폭에서 칩·버튼 4개가 한 줄에 들어가고 가로 스크롤이 생기지 않는지
- 크기 조절값이 localStorage(`fhc_roi_v1`)에 저장돼 새로고침해도 유지되는지

사용:
    python3 tests/roi_resize_check.py                 # 합성 영상(/workspace/tmp-fh/case/test_q1.mp4)
    FHC_REAL=/workspace/attachments/<날짜>/<영상>.mp4 python3 tests/roi_resize_check.py
"""
import asyncio, http.server, socketserver, threading, os, functools, json, re

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '/workspace/tmp-fh/case/test_q1.mp4')
# 대표 화면용 실제 경기 영상 (없으면 합성 영상으로 대체)
REAL_SHOT = os.environ.get(
    'FHC_SHOT_VIDEO',
    '/workspace/attachments/2026-12-16/풋살_하이라이트_20261216_0900-08160f085aae4a57a95b69044e553254.mp4')
PORT = int(os.environ.get('FHC_PORT', '8841'))
SHOT = os.environ.get('FHC_SHOT', '/workspace/tmp-fh/roi-resize-mobile.png')
STEP = 0.025


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=120000, step=150):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def boxes(pg):
    return await pg.evaluate("""JSON.parse(JSON.stringify(__fhc.state.roi.boxes.map(b=>({
        x:+b.x.toFixed(4), y:+b.y.toFixed(4), w:+b.w.toFixed(4), h:+b.h.toFixed(4)}))))""")


async def active(pg):
    return await pg.evaluate("__fhc.state.roi.active")


async def canv(pg):
    return await pg.evaluate("(()=>{const c=document.getElementById('roiCanvas');return {w:c.width,h:c.height}})()")


async def pix(pg, nx, ny):
    """캔버스 정규화 좌표(0~1)의 RGB — 오버레이가 실제로 그려졌는지 본다."""
    return await pg.evaluate("""([nx, ny]) => {
        const c = document.getElementById('roiCanvas');
        const x = Math.max(0, Math.min(c.width - 1, Math.round(nx * c.width)));
        const y = Math.max(0, Math.min(c.height - 1, Math.round(ny * c.height)));
        const d = c.getContext('2d').getImageData(x, y, 1, 1).data;
        return [d[0], d[1], d[2]];
    }""", [nx, ny])


NUDGE = re.compile(r'#roiNudge \[data-roi-dim="(w|h)"\]\[data-roi-dir="(-?1)"\]')


async def click(pg, sel):
    # 2026-12-17: 폭·높이 ± 버튼 → 슬라이더. 예전 '한 번 누름'(2.5%p)을 슬라이더 한 칸 밀기로 바꿔 같은 검사를 돌린다
    m = NUDGE.fullmatch(sel)
    if m:
        await slide_by(pg, m.group(1), int(m.group(2)) * 2.5)
        return
    await pg.click(sel)
    await pg.wait_for_timeout(120)


async def slide_by(pg, dim, pct):
    """슬라이더를 pct(%p)만큼 민 것처럼 값을 바꾸고 input·change 이벤트를 보낸다"""
    await pg.evaluate("""([dim, pct]) => {
        const i = document.getElementById(dim === 'h' ? 'roiH' : 'roiW');
        if (i.disabled) return;
        i.value = String(Math.min(+i.max, Math.max(+i.min, +i.value + pct)));
        i.dispatchEvent(new Event('input', {bubbles: true}));
        i.dispatchEvent(new Event('change', {bubbles: true}));
    }""", [dim, pct])
    await pg.wait_for_timeout(120)


async def pt(pg, nx, ny):
    b = await pg.locator('#roiCanvas').bounding_box()
    return b['x'] + nx * b['width'], b['y'] + ny * b['height']


async def drag(pg, a, b):
    await pg.locator('#roiCanvas').scroll_into_view_if_needed()
    await pg.wait_for_timeout(60)
    x1, y1 = await pt(pg, a[0], a[1])
    x2, y2 = await pt(pg, b[0], b[1])
    await pg.mouse.move(x1, y1)
    await pg.mouse.down()
    await pg.mouse.move((x1 + x2) / 2, (y1 + y2) / 2, steps=5)
    await pg.mouse.move(x2, y2, steps=5)
    await pg.mouse.up()
    await pg.wait_for_timeout(160)


async def main():
    H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'file': os.path.basename(REAL), 'step': STEP, 'checks': {}}
    C = out['checks']
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)
        pg = await ctx.new_page()
        errors = []
        pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
        await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        # 처음 쓰는 사람은 골 위주 모드를 위해 좌우 박스가 켜진 채 시작한다 (2026-12-17)
        out['first_use'] = await pg.evaluate(
            "({on: __fhc.state.roi.on, n: __fhc.state.roi.boxes.length, goal: __fhc.state.goalMode,"
            " goalChecked: document.getElementById('goalToggle').checked})")
        C['first_use_default'] = out['first_use'] == {'on': True, 'n': 2, 'goal': True, 'goalChecked': True}
        # 이 검사는 '박스 없음 → 그리기' 흐름부터 보므로 꺼진 빈 상태를 저장해 두고 다시 연다
        await pg.evaluate("localStorage.setItem('fhc_roi_v1', JSON.stringify({on:false, boxes:[]}))")
        await pg.reload()
        await pg.wait_for_timeout(400)
        await pg.set_input_files('#fileInput', REAL)
        await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        await pg.click('#toStep2')
        await pg.wait_for_timeout(200)
        await pg.click('.roi-head .switch')
        await wait_for(pg, "__fhc.state.roi.on===true && document.getElementById('roiCanvas').width>320")

        # 박스가 없어도 칩(1번 골대·2번 골대·센터)은 보이고, 크기 슬라이더·지우기는 꺼져 있어야 한다 (2026-12-18)
        C['empty_state_ok'] = await pg.evaluate(
            "!document.getElementById('roiPick').hidden && document.getElementById('roiW').disabled"
            " && document.getElementById('roiDel').disabled")

        # ---------- 좌우 자동 배치 ----------
        await click(pg, '#roiPreset')
        await pg.wait_for_timeout(500)
        out['preset'] = await boxes(pg)
        C['preset_ok'] = (len(out['preset']) == 2
                          and abs(out['preset'][0]['x']) < 0.01 and abs(out['preset'][0]['w'] - 0.2) < 0.01
                          and abs(out['preset'][1]['x'] - 0.8) < 0.01 and abs(out['preset'][1]['h'] - 0.68) < 0.01)
        out['pick_visible'] = await pg.evaluate(
            "({pick:!document.getElementById('roiPick').hidden, nudge:!document.getElementById('roiNudge').hidden,"
            " chips:[...document.querySelectorAll('#roiPick .roi-chip')].map(e=>({t:e.textContent.trim(),"
            " disabled:e.disabled, on:e.classList.contains('on'), pressed:e.getAttribute('aria-pressed')}))})")
        C['pick_row_shown'] = (out['pick_visible']['pick'] and out['pick_visible']['nudge']
                               and len(out['pick_visible']['chips']) == 3
                               and [c['t'] for c in out['pick_visible']['chips']] == ['1번 골대', '2번 골대', '센터']
                               and all(not c['disabled'] for c in out['pick_visible']['chips']))
        C['preset_selects_first'] = (out['pick_visible']['chips'][0]['on']
                                     and out['pick_visible']['chips'][0]['pressed'] == 'true'
                                     and await active(pg) == 0)

        # ---------- 칩으로 2번 박스 선택 ----------
        await click(pg, '#roiPick [data-roi-box="1"]')
        out['after_chip2'] = await pg.evaluate(
            "({active:__fhc.state.roi.active, chips:[...document.querySelectorAll('#roiPick .roi-chip')]"
            ".map(e=>[e.classList.contains('on'), e.getAttribute('aria-pressed')])})")
        C['chip_select_ok'] = (out['after_chip2']['active'] == 1
                               and out['after_chip2']['chips'][1] == [True, 'true']
                               and out['after_chip2']['chips'][0] == [False, 'false'])

        # ---------- 폭 + : 오른쪽 끝(1.0)에 붙은 골대는 그 끝을 고정하고 왼쪽으로 넓어진다 ----------
        cv = await canv(pg)
        probe = (0.79, 0.55)                      # 0.8 → 0.775 로 왼쪽 경계가 넓어진 뒤 덮이는 지점
        before_px = await pix(pg, *probe)
        await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        out['w_plus_1'] = await boxes(pg)
        mid_px = await pix(pg, *probe)
        C['w_plus_step'] = (abs(out['w_plus_1'][1]['w'] - (0.2 + STEP)) < 0.002
                            and abs(out['w_plus_1'][1]['x'] - (1 - (0.2 + STEP))) < 0.002)
        C['overlay_redrawn'] = before_px != mid_px
        out['probe_pixels'] = {'before': before_px, 'after_w_plus': mid_px, 'canvas': cv}

        await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        out['w_plus_2'] = await boxes(pg)
        C['w_plus_twice'] = (abs(out['w_plus_2'][1]['w'] - (0.2 + 2 * STEP)) < 0.002
                             and abs(out['w_plus_2'][1]['x'] - (1 - (0.2 + 2 * STEP))) < 0.002)

        await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="-1"]')
        out['w_minus'] = await boxes(pg)
        C['w_minus_back'] = (abs(out['w_minus'][1]['w'] - (0.2 + STEP)) < 0.002
                             and abs(out['w_minus'][1]['x'] - out['w_plus_1'][1]['x']) < 0.002)

        # ---------- 높이 ----------
        await click(pg, '#roiNudge [data-roi-dim="h"][data-roi-dir="1"]')
        out['h_plus'] = await boxes(pg)
        cy = 0.22 + 0.68 / 2
        C['h_plus_step'] = (abs(out['h_plus'][1]['h'] - (0.68 + STEP)) < 0.002
                            and abs(out['h_plus'][1]['y'] - (cy - (0.68 + STEP) / 2)) < 0.002)
        await click(pg, '#roiNudge [data-roi-dim="h"][data-roi-dir="-1"]')
        out['h_minus'] = await boxes(pg)
        C['h_minus_back'] = abs(out['h_minus'][1]['h'] - 0.68) < 0.002 and abs(out['h_minus'][1]['y'] - 0.22) < 0.002

        # 1번 박스는 그대로여야 한다(선택한 박스만 바뀐다)
        C['only_selected_box'] = (abs(out['h_minus'][0]['w'] - 0.2) < 0.001
                                  and abs(out['h_minus'][0]['h'] - 0.68) < 0.001)

        # ---------- 박스를 탭하면 선택 전환 (이동 없음) ----------
        x, y = await pt(pg, 0.10, 0.55)
        await pg.mouse.click(x, y)
        await pg.wait_for_timeout(200)
        out['after_tap_box1'] = {'active': await active(pg), 'boxes': await boxes(pg)}
        C['tap_selects'] = (out['after_tap_box1']['active'] == 0
                            and out['after_tap_box1']['boxes'] == out['h_minus'])

        # ---------- 끌어서 이동은 그대로 ----------
        await drag(pg, (0.10, 0.55), (0.16, 0.50))
        out['after_drag'] = await boxes(pg)
        C['drag_move_ok'] = (abs(out['after_drag'][0]['x'] - 0.06) < 0.03
                             and abs(out['after_drag'][0]['y'] - 0.17) < 0.03)

        # ---------- 최소 · 최대 · 경계 clamp ----------
        async def set_boxes(bs):
            await pg.evaluate("(bs)=>__fhc.roiSetBoxes(bs)", bs)
            await pg.wait_for_timeout(500)

        await set_boxes([{'x': 0.4, 'y': 0.1, 'w': 0.05, 'h': 0.05}])
        for _ in range(5):
            await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="-1"]')
        out['min_w'] = await boxes(pg)
        C['min_clamp'] = abs(out['min_w'][0]['w'] - 0.04) < 0.001

        await set_boxes([{'x': 0.4, 'y': 0.1, 'w': 0.79, 'h': 0.2}])
        for _ in range(4):
            await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        out['max_w'] = await boxes(pg)
        C['max_clamp'] = abs(out['max_w'][0]['w'] - 0.80) < 0.001

        await set_boxes([{'x': 0.0, 'y': 0.2, 'w': 0.3, 'h': 0.6}])
        await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        out['edge_w'] = await boxes(pg)
        C['edge_clamp'] = (abs(out['edge_w'][0]['w'] - 0.325) < 0.002
                           and out['edge_w'][0]['x'] >= 0
                           and out['edge_w'][0]['x'] + out['edge_w'][0]['w'] <= 1.0001)

        # ---------- 박스가 하나뿐이면 2번 골대 칩은 '빈 슬롯' 표시, 고르면 슬라이더가 꺼진다 ----------
        out['single_box_chips'] = await pg.evaluate(
            "[...document.querySelectorAll('#roiPick .roi-chip')].map(e=>[e.disabled, e.classList.contains('empty')])")
        await click(pg, '#roiPick [data-roi-box="1"]')
        out['empty_slot_sliders'] = await pg.evaluate("document.getElementById('roiW').disabled")
        C['second_slot_empty'] = (out['single_box_chips'][1] == [False, True] and out['empty_slot_sliders'] is True)
        await click(pg, '#roiPick [data-roi-box="0"]')

        # ---------- 아주 작은 박스도 멀리서 끌어 옮긴다 (2026-12-18 "박스가 작아지면서 옮기기가 불편해") ----------
        await set_boxes([{'x': 0.30, 'y': 0.30, 'w': 0.04, 'h': 0.05}])
        await click(pg, '#roiPick [data-roi-box="0"]')
        await drag(pg, (0.70, 0.80), (0.60, 0.70))     # 박스에서 한참 떨어진 곳에서 시작
        out['small_drag'] = await boxes(pg)
        C['small_box_drag_ok'] = (len(out['small_drag']) == 1 and abs(out['small_drag'][0]['x'] - 0.20) < 0.01
                                  and abs(out['small_drag'][0]['y'] - 0.20) < 0.01
                                  and abs(out['small_drag'][0]['w'] - 0.04) < 0.001)
        # 탭하면 선택한 박스의 가운데가 그 자리로 (센터 박스가 없는 곳)
        x, y = await pt(pg, 0.5, 0.85)
        await pg.mouse.click(x, y)
        await pg.wait_for_timeout(200)
        out['small_tap'] = await boxes(pg)
        C['tap_place_ok'] = (len(out['small_tap']) == 1
                             and abs(out['small_tap'][0]['x'] + 0.02 - 0.5) < 0.01
                             and abs(out['small_tap'][0]['y'] + 0.025 - 0.85) < 0.01)

        # ---------- 모바일 배치: 폭·높이 슬라이더 두 줄, 가로 스크롤 없음 ----------
        out['layout'] = await pg.evaluate("""(() => {
            const n = [...document.querySelectorAll('#roiNudge input[type=range]')];
            const r = n.map(e => e.getBoundingClientRect());
            return {
              viewport: window.innerWidth,
              docScrollW: document.scrollingElement.scrollWidth,
              rows: new Set(r.map(x => Math.round(x.top))).size,
              widths: r.map(x => Math.round(x.width)),
              heights: r.map(x => Math.round(x.height)),
              rightMost: Math.round(Math.max(...r.map(x => x.right))),
              leftMost: Math.round(Math.min(...r.map(x => x.left))),
              pickRows: new globalThis.Set([...document.querySelectorAll('#roiPick .roi-chip')]
                          .map(e => Math.round(e.getBoundingClientRect().top))).size,
              labels: [...document.querySelectorAll('#roiNudge .roi-slider .lab')].map(e => e.textContent.trim())
            };
        })()""")
        L = out['layout']
        C['layout_mobile'] = (L['rows'] == 2 and L['pickRows'] == 1
                              and L['docScrollW'] <= L['viewport']
                              and L['rightMost'] <= L['viewport'] and L['leftMost'] >= 0
                              and all(w > 150 for w in L['widths'])
                              and L['labels'] == ['폭', '높이'])

        # ---------- 실제로 손가락처럼 슬라이더 손잡이를 끌어 본다 ----------
        await click(pg, '#roiPick [data-roi-box="0"]')
        b0 = (await boxes(pg))[0]
        rect = await pg.evaluate("(()=>{const r=document.getElementById('roiW').getBoundingClientRect();"
                                 "return [r.left,r.top,r.width,r.height];})()")
        frac = (b0['w'] * 100 - 4) / (80 - 4)
        sx = rect[0] + 13 + frac * (rect[2] - 26)
        sy = rect[1] + rect[3] / 2
        await pg.mouse.move(sx, sy)
        await pg.mouse.down()
        for k in range(1, 9):
            await pg.mouse.move(sx + k * 5, sy)
            await pg.wait_for_timeout(16)
        await pg.mouse.up()
        await pg.wait_for_timeout(200)
        b0b = (await boxes(pg))[0]
        out['slider_drag'] = {'before': b0, 'after': b0b,
                              'label': await pg.inner_text('#roiWVal')}
        # 화면 끝에 붙지 않은 박스는 가운데를 고정한 채 커진다
        C['slider_drag_ok'] = (b0b['w'] > b0['w'] + 0.02
                               and abs((b0b['x'] + b0b['w'] / 2) - (b0['x'] + b0['w'] / 2)) < 0.006
                               and out['slider_drag']['label'] == str(round(b0b['w'] * 100)) + '%')
        # 원래 폭으로 되돌린다
        await pg.evaluate("(w)=>{const i=document.getElementById('roiW');i.value=String(w*100);"
                          "i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));}",
                          b0['w'])
        C['labels'] = L['labels']
        out['layout_ok'] = C['layout_mobile']

        # ---------- 빈 곳을 끌어도 새 박스가 생기지 않는다 · 빈 슬롯은 탭으로 놓는다 · 초기화 ----------
        n0 = len(await boxes(pg))
        await drag(pg, (0.34, 0.30), (0.52, 0.62))
        out['after_empty_drag'] = await boxes(pg)
        await click(pg, '#roiPick [data-roi-box="1"]')
        x, y = await pt(pg, 0.30, 0.75)
        await pg.mouse.click(x, y)
        await pg.wait_for_timeout(200)
        out['after_slot_place'] = await boxes(pg)
        C['no_accidental_box'] = len(out['after_empty_drag']) == n0
        C['slot_place_ok'] = (len(out['after_slot_place']) == n0 + 1
                              and abs(out['after_slot_place'][-1]['x'] + out['after_slot_place'][-1]['w'] / 2 - 0.30) < 0.02)
        await click(pg, '#roiClear')
        out['after_clear'] = {'boxes': await boxes(pg), 'center': await pg.evaluate("__fhc.state.roi.center")}
        C['clear_ok'] = out['after_clear']['boxes'] == [] and out['after_clear']['center'] is None

        out['errors'] = errors

        # ---------- 저장(localStorage) → 새로고침 후 유지 ----------
        await pg.evaluate("(bs)=>__fhc.roiSetBoxes(bs)", [{'x': 0.75, 'y': 0.2, 'w': 0.2, 'h': 0.6},
                                                          {'x': 0.0, 'y': 0.22, 'w': 0.2, 'h': 0.68}])
        await pg.wait_for_timeout(500)
        await click(pg, '#roiPick [data-roi-box="0"]')
        await click(pg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        out['before_reload'] = await boxes(pg)
        out['stored'] = await pg.evaluate("localStorage.getItem('fhc_roi_v1')")
        await pg.reload()
        await pg.wait_for_timeout(700)
        out['after_reload'] = await boxes(pg)
        C['persist_ok'] = (len(out['after_reload']) == 2
                           and abs(out['after_reload'][0]['w'] - out['before_reload'][0]['w']) < 0.001
                           and abs(out['after_reload'][0]['x'] - out['before_reload'][0]['x']) < 0.001)
        out['errors'] = errors
        await ctx.close()

        # ---------- 실제 경기 영상으로 대표 화면 ----------
        vis = await b.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)
        vpg = await vis.new_page()
        verrors = []
        vpg.on("console", lambda m: verrors.append(["console:" + m.type, m.text]) if m.type == "error" else None)
        vpg.on("pageerror", lambda e: verrors.append(["pageerror", str(e)]))
        await vpg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
        await vpg.wait_for_timeout(400)
        await vpg.set_input_files('#fileInput', REAL_SHOT if os.path.exists(REAL_SHOT) else REAL)
        await wait_for(vpg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        await vpg.click('#toStep2')
        await vpg.wait_for_timeout(250)
        # 처음 쓰는 사람은 골대 박스가 이미 켜져 있다 (2026-12-17) — 꺼져 있을 때만 켠다
        if not await vpg.evaluate("__fhc.state.roi.on"):
            await vpg.click('.roi-head .switch')
        await wait_for(vpg, "__fhc.state.roi.on===true && document.getElementById('roiCanvas').width>320")
        await vpg.click('#roiPreset')
        await vpg.wait_for_timeout(700)
        out['visual_preset'] = await boxes(vpg)
        await click(vpg, '#roiPick [data-roi-box="0"]')
        # 1번(왼쪽) 골대를 두 단계 넓히고 한 단계 낮춤 — 슬라이더를 민 결과가 화면에 보이도록
        await click(vpg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        await click(vpg, '#roiNudge [data-roi-dim="w"][data-roi-dir="1"]')
        await click(vpg, '#roiNudge [data-roi-dim="h"][data-roi-dir="-1"]')
        await vpg.wait_for_timeout(300)
        out['visual_boxes'] = await boxes(vpg)
        out['visual_hint'] = (await vpg.inner_text('#roiHint')).strip()
        # 토스트(2.6초)가 사라진 뒤에 찍어야 버튼이 가려지지 않는다
        await vpg.wait_for_timeout(3200)
        await vpg.evaluate("window.scrollTo(0,0)")
        await vpg.wait_for_timeout(300)
        await vpg.screenshot(path=SHOT, full_page=True)
        out['screenshot'] = SHOT
        shot_stage = SHOT.replace('.png', '-stage.png')
        try:
            await vpg.locator('#roiBody').screenshot(path=shot_stage)
            out['stage_screenshot'] = shot_stage
        except Exception as e:
            out['stage_screenshot'] = 'fail: ' + str(e)
        out['visual_errors'] = verrors
        await vis.close()
        await b.close()
    srv.shutdown()
    bad = [k for k, v in C.items() if v is not True and k != 'labels']
    out['RESULT'] = 'ALL PASS' if not bad and not out['errors'] else 'FAIL'
    out['failed'] = bad
    print(json.dumps(out, ensure_ascii=False, indent=2))


asyncio.run(main())
