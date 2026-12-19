"""골 위주 모드(2026-12-17 기본값) 동작 확인 — 합성 영상으로 장면마다 기대 결과를 정해 둔다.

60초 합성 영상 (왼쪽 골대 박스 = 좌우 자동 배치의 1번 박스 안에서 흰 '골네트'가 출렁임)
  10초  중간 환호 + 골네트 출렁임   → 🥅 골대+소리 · 담김(체크)
  25초  중간 환호, 골대 조용         → 🔊 환호만 · 목록에 있지만 체크 꺼짐
  40초  가장 큰 환호, 골대 조용      → 담김 (멀리 있는 작은 골대에서 터진 골 대비)
  52초  골네트 출렁임만, 소리 없음   → 후보 아님 (카메라 앞을 지나가는 사람 등 오탐 방지)
그리고
  - 10초·25초 장면은 앞뒤 여유가 겹친다: 담긴 장면과 빼 둔 장면은 합치지 않고 겹친 부분만 나눈다
  - 골 위주 모드를 끄면 세 환호가 모두 체크된다 (예전 동작)
  - 골대 박스를 끄면 골 위주 모드여도 소리 기준으로 동작하고 안내가 붙는다
  - 처음 쓰는 사람은 골대 박스(좌우)와 골 위주 모드가 켜진 채 시작한다

실제 기준 장면 (samples/futsal-sample-2m.mp4, 2026-12-17 사용자 확인 — "1분~1분3초가 하이라이트")
  - 기본 좌우 박스 + 골 위주에서, 보통·민감 모두 체크된 클립은 1:00~1:03을 덮는 하나뿐
  - 22.75초(약한 소리 + 카메라 앞 통행인 움직임)·29.25초(짧은 함성, 골대 움직임 없음)는 체크 꺼짐

사용:
    python3 tests/goal_mode_check.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading, wave

import numpy as np
from playwright.async_api import async_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')
PORT = int(os.environ.get('FHC_PORT', '8861'))
SR = 44100
DUR = 60
CHEERS = [(10, 0.5), (25, 0.5), (40, 1.0)]      # (시각, 세기)
NET = [(9.5, 12.5), (51.5, 54.0)]               # 골네트가 출렁이는 구간


class Q(socketserver.TCPServer):
    allow_reuse_address = True


def make_video(path):
    n = SR * DUR
    t = np.arange(n) / SR
    rng = np.random.default_rng(3)
    x = 0.006 * np.sin(2 * np.pi * 120 * t) + 0.004 * rng.standard_normal(n)
    for p, amp in CHEERS:
        L = 3.2
        i0, i1 = int(p * SR), int((p + L) * SR)
        seg = np.arange(i1 - i0) / SR
        env = np.minimum(1, seg / 0.15) * np.minimum(1, (L - seg) / 0.5)
        x[i0:i1] += amp * env * (0.75 * np.sin(2 * np.pi * 700 * seg) + 0.2 * rng.standard_normal(len(seg)))
    x = np.clip(x, -1, 1)
    wav = path + '.wav'
    with wave.open(wav, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((x * 32767).astype('<i2').tobytes())
    # 골네트: 왼쪽 골대 박스(가로 0~20%, 세로 22~90%) 안의 흰 사각형이 0.2초마다 위치를 바꿔 깜빡인다
    en = '+'.join(f'between(t,{a},{b})' for a, b in NET)
    vf = (f"drawbox=x=30:y=130:w=70:h=150:color=white@0.9:t=fill:enable='({en})*lt(mod(t,0.4),0.2)',"
          f"drawbox=x=45:y=150:w=70:h=150:color=white@0.9:t=fill:enable='({en})*gte(mod(t,0.4),0.2)',"
          "drawbox=x=20:y=120:w=6:h=170:color=gray:t=fill")
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=0x1f6b3a:s=640x360:r=15:d={DUR}',
                    '-i', wav, '-vf', vf, '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-preset', 'ultrafast',
                    '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-shortest', path], check=True)
    os.remove(wav)


async def scan(pg, goal, roi_on):
    await pg.evaluate("([g, r]) => { __fhc.state.goalMode = g; __fhc.state.roi.on = r; __fhc.state.clips = []; }",
                      [goal, roi_on])
    await pg.evaluate("__fhc.scanAll()")
    await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=300000)
    clips = await pg.evaluate("""__fhc.state.clips.map(c => ({peak: +c.peak.toFixed(2), s: +c.start.toFixed(1),
        e: +c.end.toFixed(1), label: c.label, basis: c.basis, inc: c.included, mz: +(c.motionZ || 0).toFixed(1),
        st: +c.strength.toFixed(2), cheer: c.cheer, hidden: !!c.goalHidden}))""")
    note = await pg.inner_text('#candNote')
    return clips, note


def near(clips, t):
    m = [c for c in clips if c['s'] <= t <= c['e']]
    return m[0] if m else None


async def main():
    os.makedirs(OUT, exist_ok=True)
    video = os.path.join(OUT, 'goal_mode.mp4')
    make_video(video)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=REPO)
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = Q(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res, fails = {}, []
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context()
        # 웹폰트는 오프라인 테스트 환경에서 닿지 않는다 — 빈 응답으로 대신해 콘솔 에러를 막는다
        await ctx.route("**://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
        await ctx.route("**://fonts.gstatic.com/**", lambda r: r.fulfill(status=204, body=""))
        pg = await ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
        await pg.evaluate("localStorage.clear()")
        await pg.reload()
        res['first_use'] = await pg.evaluate("""({roi: __fhc.state.roi.on, boxes: __fhc.state.roi.boxes.map(b => [b.x, b.w]),
            goal: __fhc.state.goalMode, toggle: document.getElementById('goalToggle').checked})""")
        if res['first_use'] != {'roi': True, 'boxes': [[0, 0.2], [0.8, 0.2]], 'goal': True, 'toggle': True}:
            fails.append(f"처음 기본값이 다름 {res['first_use']}")
        await pg.set_input_files('#fileInput', video)
        await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")

        # 1) 골 위주 (기본값)
        clips, note = await scan(pg, True, True)
        res['goal'] = {'clips': clips, 'note': note}
        a, bb, c = near(clips, 11), near(clips, 26), near(clips, 41)
        if not (a and a['basis'] == 'both' and a['inc'] and a['label'] == '⚽ 골'):
            fails.append(f"10초(소리+골네트)가 ⚽ 골로 담기지 않음 {a}")
        if not (bb and not bb['inc'] and bb['hidden'] and bb['label'] == '🔊 환호만'):
            fails.append(f"25초(소리만, 중간)가 숨겨진 '🔊 환호만'이 아님 {bb}")
        if not (c and c['inc']):
            fails.append(f"40초(가장 큰 환호)가 담기지 않음 {c}")
        # 3단계 목록: 숨긴 후보는 안 보이고 '보기' 버튼으로 나타난다
        await pg.evaluate("__fhc.setStep(3)")
        ui = await pg.evaluate("""(() => ({rows: document.querySelectorAll('#clipArea .clip').length,
            btn: document.getElementById('hiddenToggle').hidden ? '' : document.getElementById('hiddenToggle').textContent}))()""")
        await pg.click('#hiddenToggle')
        ui['rows_all'] = await pg.evaluate("document.querySelectorAll('#clipArea .clip').length")
        await pg.click('#selAll')
        ui['inc_after_selall_shown'] = await pg.evaluate("__fhc.state.clips.filter(c=>c.included).length")
        # 직접 체크한 후보는 계속 보이고, 숨긴 후보가 더 없으면 '보기' 버튼도 사라진다
        await pg.click('#hiddenToggle') if not await pg.evaluate("document.getElementById('hiddenToggle').hidden") else None
        await pg.evaluate("__fhc.state.showHidden = false")
        await pg.click('#selAll')   # 다시 그리기 (보기 끈 상태)
        ui['rows_back'] = await pg.evaluate("document.querySelectorAll('#clipArea .clip').length")
        ui['btn_after'] = await pg.evaluate("document.getElementById('hiddenToggle').hidden")
        await pg.evaluate("__fhc.setStep(2)")
        res['goal_ui'] = ui
        if not (ui['rows'] == 2 and '1개 보기' in ui['btn'] and ui['rows_all'] == 3
                and ui['inc_after_selall_shown'] == 3 and ui['rows_back'] == 3 and ui['btn_after'] is True):
            fails.append(f"3단계 숨김/보기 동작이 다름 {ui}")
        if near(clips, 52.5):
            fails.append(f"52초(골네트만)가 후보로 잡힘 {near(clips, 52.5)}")
        # 담긴 클립과 빼 둔 클립은 겹치지 않는다 (합치기에서 빼 둔 장면이 딸려 들어오지 않게)
        if any(x['s'] < y['e'] - 0.05 and y['s'] < x['e'] - 0.05
               for i, x in enumerate(clips) for y in clips[i + 1:]):
            fails.append(f"골 위주 후보끼리 겹침 {clips}")
        if '골 같은 장면 2개' not in note or '목록에서 뺐어요' not in note:
            fails.append(f"안내 문구에 골 위주 설명이 없음: {note}")
        # 합칠 때 체크 꺼진 장면은 빠진다
        res['goal_selected_total'] = await pg.evaluate(
            "__fhc.exportSegments(__fhc.state.clips.filter(c=>c.included)).reduce((s,g)=>s+g.end-g.start,0)")

        # 2) 골 위주 끔 → 예전처럼 모두 체크
        clips2, _ = await scan(pg, False, True)
        res['sound'] = clips2
        if not (all(x['inc'] for x in clips2) and all(near(clips2, t) for t in (11, 26, 41))):
            fails.append(f"골 위주를 끄면 세 환호가 모두 체크돼야 함 {clips2}")

        # 3) 골대 박스 끔 → 소리 기준 + 안내
        clips3, note3 = await scan(pg, True, False)
        res['no_roi'] = {'clips': clips3, 'note': note3}
        # 골 위주는 박스 없이도 환호 길이로 동작한다 — 합성 환호 셋은 모두 길게 이어져 골로 남는다
        if not (all(x['inc'] for x in clips3) and all(near(clips3, t) for t in (11, 26, 41))
                and '골대 박스를 켜면' in note3):
            fails.append(f"골대 박스가 꺼졌을 때 동작/안내가 다름 {res['no_roi']}")
        # 4) 실제 샘플: 1:00~1:03 만 담겨야 한다
        sample = os.path.join(REPO, 'samples', 'futsal-sample-2m.mp4')
        await pg.evaluate("localStorage.clear()")
        await pg.reload()
        await pg.set_input_files('#fileInput', sample)
        await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        for sens in ('normal', 'high'):
            await pg.evaluate("(s) => { __fhc.state.sens = s; }", sens)
            cl, nt = await scan(pg, True, True)
            res['sample_' + sens] = cl
            inc = [c for c in cl if c['inc']]
            if not (len(inc) == 1 and inc[0]['s'] <= 60 and inc[0]['e'] >= 63 and inc[0]['label'] == '⚽ 골'):
                fails.append(f"샘플({sens}): 체크된 클립이 1:00~1:03 하나가 아님 {inc}")
            if any(not c['inc'] and not c['hidden'] for c in cl):
                fails.append(f"샘플({sens}): 골이 아닌데 숨기지 않은 후보 {cl}")
            for t in (22.75, 29.25):
                if any(c['s'] <= t <= c['e'] for c in inc):
                    fails.append(f"샘플({sens}): {t}초 장면이 담김 {inc}")
            # 빼 둔 클립의 근거 배지는 라벨과 맞아야 한다 (🔊 환호만 ↔ 소리)
        # 골대 박스를 꺼도(환호 길이만으로) 1:00~1:03 만 남는다
        await pg.evaluate("__fhc.state.sens = 'normal'")
        cl, nt = await scan(pg, True, False)
        res['sample_no_roi'] = cl
        inc = [c for c in cl if c['inc']]
        if not (len(inc) == 1 and inc[0]['s'] <= 60 and inc[0]['e'] >= 63):
            fails.append(f"샘플(박스 없음): 체크된 클립이 1:00~1:03 하나가 아님 {cl}")
        if errors:
            fails.append(f"페이지 에러 {errors}")
        await b.close()
    srv.shutdown()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
