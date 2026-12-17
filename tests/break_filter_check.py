"""쉬는 시간(카메라 앞에 사람이 서서 떠드는 장면) 빼기 확인 (2026-12-17).

합성 영상 120초: 잔디 바탕에 선수 10명이 움직인다.
  60~110초  카메라 바로 앞에 사람 둘(큰 사각형)이 서서 화면 아래쪽을 가린다 = 쉬는 시간
  20~23초   카메라 앞을 사람이 잠깐 지나간다                                   = 경기 중
확인
  1) breakShare: 65~95초 구간 ≥ 0.5, 15~35초 구간 < 0.5
  2) applyGoalMode: 담겨 있던 두 후보 중 쉬는 시간 쪽만 isBreak(체크 해제)로 표시되고, 경기 쪽은 그대로
  3) 움직임 분석이 없으면 아무것도 빼지 않는다
  4) FHC_BREAK_VIDEO(제보 영상)를 주면: 전체 분석 결과 목록(숨긴 후보 포함)에 1:09 이후 클립이 하나도 없다
     — 쉬는 시간은 '☕' 같은 표시로 남기지 않고 아예 지운다 ("커피표시 같은걸로 냅둘필요 없어")
FHC_BREAK_VIDEO=<경로> 를 주면 그 영상(사용자 제보)도 전체 분석해 클립 목록을 출력한다(판정 없이 참고용).

사용:
    python3 tests/break_filter_check.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading

from playwright.async_api import async_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')
PORT = int(os.environ.get('FHC_PORT', '8875'))
EXTRA = os.environ.get('FHC_BREAK_VIDEO', '')
DUR = 120


class Q(socketserver.TCPServer):
    allow_reuse_address = True


def make_video(path):
    inputs = ['-f', 'lavfi', '-i', f'color=c=0x2e8b3a:s=640x360:r=10:d={DUR}']
    chains, last = [], '[0:v]'
    for k in range(10):
        col = 'yellow' if k % 2 else 'orange'
        inputs += ['-f', 'lavfi', '-i', f'color=c={col}:s=10x22:r=10:d={DUR}']
        bx = f"80+480*(0.5+0.45*sin(t*{0.35 + 0.07 * k}+{k}))"
        by = f"110+180*(0.5+0.45*cos(t*{0.29 + 0.05 * k}+{2 * k}))"
        chains.append(f"{last}[{k + 1}:v]overlay=x='{bx}':y='{by}':eval=frame[v{k}]")
        last = f'[v{k}]'
    n = 11
    # 쉬는 시간: 카메라 앞 사람 둘 (60~110초, 조금씩 움직임)
    for k, (x0, col) in enumerate([(60, '0x202020'), (360, '0xe0702a')]):
        inputs += ['-f', 'lavfi', '-i', f'color=c={col}:s=170x260:r=10:d={DUR}']
        chains.append(f"{last}[{n}:v]overlay=x='{x0}+15*sin(t*0.7+{k})':y=110:eval=frame:enable='between(t,60,110)'[b{k}]")
        last = f'[b{k}]'; n += 1
    # 잠깐 지나가는 사람 (20~23초)
    inputs += ['-f', 'lavfi', '-i', f'color=c=0x202020:s=150x260:r=10:d={DUR}']
    chains.append(f"{last}[{n}:v]overlay=x='-150+260*(t-20)':y=100:eval=frame:enable='between(t,20,23)'[vout]")
    subprocess.run(['ffmpeg', '-v', 'error', '-y'] + inputs +
                   ['-f', 'lavfi', '-i', f'anoisesrc=a=0.02:d={DUR}:r=44100',
                    '-filter_complex', ';'.join(chains), '-map', '[vout]', '-map', f'{n + 1}:a',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                    '-t', str(DUR), path], check=True)


async def main():
    os.makedirs(OUT, exist_ok=True)
    video = os.path.join(OUT, 'break_filter.mp4')
    make_video(video)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=REPO)
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = Q(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res, fails = {}, []
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await (await b.new_context()).new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
        await pg.evaluate("localStorage.clear()")
        await pg.reload()
        await pg.set_input_files('#fileInput', video)
        await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        r = await pg.evaluate("""async () => {
            const m = await __fhc.analyzeMotion(__fhc.state.files[0], __fhc.state.roi.boxes, () => {});
            const mk = (s, e) => ({ peak: (s + e) / 2, start: s, end: e, strength: 1, audioZ: 9, cheer: 30,
                                     basis: 'both', motionZ: 4, included: true, label: '' });
            const list = [mk(15, 35), mk(65, 95)];
            __fhc.applyGoalMode(list, true, m);
            const list2 = [mk(65, 95)];
            __fhc.applyGoalMode(list2, true, null);
            return { clear: m.turfClear, play: __fhc.breakShare(m, 15, 35), rest: __fhc.breakShare(m, 65, 95),
                     clips: list.map(c => ({ s: c.start, inc: c.included, brk: !!c.isBreak })),
                     noMotion: list2.map(c => ({ inc: c.included, label: c.label })) };
        }""")
        res['synthetic'] = r
        if not (r['rest'] is not None and r['rest'] >= 0.5 and r['play'] is not None and r['play'] < 0.5):
            fails.append(f"가려진 비율이 기대와 다름 play={r['play']} rest={r['rest']}")
        c = {x['s']: x for x in r['clips']}
        if not (c[15]['inc'] and not c[15]['brk'] and not c[65]['inc'] and c[65]['brk']):
            fails.append(f"쉬는 시간만 빠지지 않음 {r['clips']}")
        if not r['noMotion'][0]['inc']:
            fails.append(f"움직임 분석 없이 빠짐 {r['noMotion']}")
        if EXTRA:
            await pg.evaluate("__fhc.state.files = []; __fhc.state.clips = []")
            await pg.set_input_files('#fileInput', EXTRA)
            await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
            await pg.evaluate("__fhc.scanAll()")
            await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=600000)
            res['extra'] = await pg.evaluate("""__fhc.state.clips.map(c => [+c.start.toFixed(1), +c.end.toFixed(1),
                c.label, c.included, c.breakShare == null ? null : +c.breakShare.toFixed(2)])""")
            res['extra_toggle'] = await pg.evaluate("document.getElementById('hiddenToggle').textContent")
            late = [x for x in res['extra'] if x[1] > 75]
            if late or any('☕' in x[2] for x in res['extra']):
                fails.append(f"제보 영상에 쉬는 시간 클립이 남아 있음 {res['extra']}")
        if errors:
            fails.append(f"페이지 에러 {errors}")
        await b.close()
    srv.shutdown()
    print(json.dumps(res, ensure_ascii=False))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
