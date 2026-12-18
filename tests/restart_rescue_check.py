"""골 뒤 '멈춤 → 센터 재시작'으로 숨겨진 골을 되살리는지 확인 (2026-12-17).

합성 영상 180초: 초록 바탕에 선수 10명(사각형)이 계속 움직인다.
  40초  짧은 환호 → 44~66초 모두 멈춤(공 꺼내 센터로) → 66초 센터에서 킥오프(공+선수 둘이 센터에서 출발) = 골
 100초  짧은 환호 → 104~122초 멈춤(파울) → 122초 센터가 아닌 곳에서 재개                       = 골 아님
 150초  짧은 환호, 3초만 멈춤(킥인 정도)                                                         = 골 아님
그리고 카메라 바로 앞을 큰 사람이 10~20초 동안 지나간다. 센터 박스는 선수가 지나다니지 않는
화면 위쪽 가운데(x 0.42~0.58, y 0.03~0.25)에 둔다.

확인
  1) 센터 박스 없이: 40초·100초 뒤 둘 다 멈춤→재시작을 찾는다(파울도 골로 보는 약점), 150초는 못 찾는다
  2) 센터 박스와 함께 (2026-12-18 "센터서클을 잡아주는 것도 추가"): 40초만 찾고 100초(파울)는 버린다
  3) applyGoalMode(센터 박스 있음): 숨겨진 짧은 환호 셋 중 40초만 '⚽ 골 (재시작)'으로 되살아나고
     클립 끝이 멈춤 시작+2초까지 늘어난다
  4) 활동량이 없으면(움직임 분석 없음) 아무것도 되살리지 않는다
실제 샘플 회귀(1:00~1:03 하나만 담김)는 goal_mode_check.py 가 본다.

사용:
    python3 tests/restart_rescue_check.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading

from playwright.async_api import async_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')
PORT = int(os.environ.get('FHC_PORT', '8873'))
DUR = 180
FREEZES = [(44, 66), (104, 122), (153, 156)]
CENTER = {'x': 0.42, 'y': 0.03, 'w': 0.16, 'h': 0.22}


class Q(socketserver.TCPServer):
    allow_reuse_address = True


def frozen_t():
    """멈춤 구간 동안 시계가 멈춘 시간 T(t) — ffmpeg 식"""
    expr = 't'
    for a, b in FREEZES:
        expr = f'({expr})-(min(max(t,{a}),{b})-{a})'
    return expr


def make_video(path):
    """선수는 overlay(프레임마다 위치 계산)로 움직인다 — drawbox 의 x/y 는 프레임마다 다시 계산되지 않는다"""
    T = frozen_t()
    aud = os.path.join(OUT, 'restart_audio.wav')
    # 군중 웅성거림 + 짧은 환호 3번 (1.6초)
    cheer = '+'.join(f"0.45*sin(2*PI*700*t)*between(t,{p},{p + 1.6})" for p in (40, 100, 150))
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    f"aevalsrc='0.02*sin(2*PI*150*t)+{cheer}':s=44100:d={DUR}",
                    '-f', 'lavfi', '-i', f'anoisesrc=a=0.02:d={DUR}:r=44100',
                    '-filter_complex', 'amix=inputs=2:normalize=0', aud], check=True)
    inputs = ['-f', 'lavfi', '-i', f'color=c=0x1f6b3a:s=640x360:r=10:d={DUR}']
    chains, last = [], '[0:v]'
    for k in range(10):
        col = 'yellow' if k % 2 else 'orange'
        inputs += ['-f', 'lavfi', '-i', f'color=c={col}:s=10x22:r=10:d={DUR}']
        bx = f"80+480*(0.5+0.45*sin(({T})*{0.35 + 0.07 * k}+{k}))"
        by = f"110+180*(0.5+0.45*cos(({T})*{0.29 + 0.05 * k}+{2 * k}))"
        chains.append(f"{last}[{k + 1}:v]overlay=x='{bx}':y='{by}':eval=frame[v{k}]")
        last = f'[v{k}]'
    # 골 뒤 킥오프: 센터(화면 위쪽 가운데)에 공과 선수 둘이 서 있다가 66초에 출발한다
    n = 11
    for k, (x0, y0, col, sz) in enumerate([(314, 30, 'white', '12x12'), (290, 20, 'orange', '10x22'), (336, 22, 'yellow', '10x22')]):
        inputs += ['-f', 'lavfi', '-i', f'color=c={col}:s={sz}:r=10:d={DUR}']
        dx = (-1, -1.4, 1.2)[k]
        chains.append(f"{last}[{n}:v]overlay=x='{x0}+if(gt(t,66),{60 * dx}*(t-66),0)':y='{y0}+if(gt(t,66),35*(t-66),0)'"
                      f":eval=frame:enable='between(t,50,72)'[k{k}]")
        last = f'[k{k}]'; n += 1
    # 파울 뒤 재개(122초): 센터가 아닌 왼쪽 아래에서 공이 출발
    inputs += ['-f', 'lavfi', '-i', f'color=c=white:s=12x12:r=10:d={DUR}']
    chains.append(f"{last}[{n}:v]overlay=x='60+if(gt(t,122),80*(t-122),0)':y=300:eval=frame:enable='between(t,110,128)'[f0]")
    last = '[f0]'; n += 1
    # 카메라 앞을 지나가는 사람 (10~20초)
    inputs += ['-f', 'lavfi', '-i', f'color=c=black:s=150x300:r=10:d={DUR}']
    chains.append(f"{last}[{n}:v]overlay=x='-200+70*(t-10)':y=60:eval=frame:enable='between(t,10,20)'[vout]")
    n += 1
    subprocess.run(['ffmpeg', '-v', 'error', '-y'] + inputs + ['-i', aud, '-filter_complex', ';'.join(chains),
                    '-map', '[vout]', '-map', f'{n}:a', '-c:v', 'libx264', '-preset', 'ultrafast',
                    '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-t', str(DUR), path], check=True)


async def main():
    os.makedirs(OUT, exist_ok=True)
    video = os.path.join(OUT, 'restart_rescue.mp4')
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
        r = await pg.evaluate("""async (center) => {
            const f = __fhc.state.files[0];
            const m0 = await __fhc.analyzeMotion(f, __fhc.state.roi.boxes, () => {});
            const m1 = await __fhc.analyzeMotion(f, __fhc.state.roi.boxes, () => {}, center);
            const at = (m, t) => { const r = __fhc.findRestart(m, t); return r ? [+r.stop.toFixed(1), +r.restart.toFixed(1)] : null; };
            const mk = (t) => ({ peak: t, start: t - 10, end: t + 6, strength: 0.6, audioZ: 5, cheer: 3,
                                  basis: 'audio', included: true, label: '' });
            const list = [mk(40.5), mk(100.5), mk(150.5)];
            __fhc.applyGoalMode(list, true, m1);
            const list2 = [mk(40.5)];
            __fhc.applyGoalMode(list2, true, null);
            const cz = []; for (let i = 0; i < m1.centerZ.length; i++) if (m1.times[i] > 60 && m1.times[i] < 75 || m1.times[i] > 118 && m1.times[i] < 128) cz.push([+m1.times[i].toFixed(1), +m1.centerZ[i].toFixed(1)]);
            return { noCenter: { r40: at(m0, 40.5), r100: at(m0, 100.5), r150: at(m0, 150.5) },
                     withCenter: { r40: at(m1, 40.5), r100: at(m1, 100.5), r150: at(m1, 150.5) }, cz: cz,
                     clips: list.map(c => ({ t: c.peak, inc: c.included, label: c.label, end: +c.end.toFixed(1) })),
                     noMotion: list2.map(c => ({ inc: c.included, label: c.label })) };
        }""", CENTER)
        res.update(r)
        a, c0 = r['noCenter'], r['withCenter']
        if not (a['r40'] and 42 <= a['r40'][0] <= 50 and 64 <= a['r40'][1] <= 72):
            fails.append(f"센터 없이 40초 뒤 멈춤→재시작을 못 찾음 {a['r40']}")
        if not a['r100']:
            fails.append(f"센터 없이 100초 뒤(파울) 멈춤→재시작을 못 찾음 — 합성 영상이 의도대로가 아님 {a['r100']}")
        if a['r150'] or c0['r150']:
            fails.append(f"3초 멈춤을 재시작으로 봄 {a['r150']} {c0['r150']}")
        if not c0['r40']:
            fails.append(f"센터 박스가 있을 때 40초(센터 킥오프)를 못 찾음 {c0}")
        if c0['r100']:
            fails.append(f"센터 박스가 있는데 100초(센터 밖 재개)를 골 재시작으로 봄 {c0['r100']}")
        c = {x['t']: x for x in r['clips']}
        if not (c[40.5]['inc'] and c[40.5]['label'] == '⚽ 골 (재시작)' and c0['r40'] and c[40.5]['end'] >= c0['r40'][0] + 1.5):
            fails.append(f"40초 후보가 되살아나지 않음 {c[40.5]}")
        if c[100.5]['inc'] or c[150.5]['inc']:
            fails.append(f"골 아닌 후보가 되살아남 {r['clips']}")
        if r['noMotion'][0]['inc']:
            fails.append(f"움직임 분석 없이 되살아남 {r['noMotion']}")
        if errors:
            fails.append(f"페이지 에러 {errors}")
        await b.close()
    srv.shutdown()
    print(json.dumps(res, ensure_ascii=False))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
