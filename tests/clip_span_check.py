"""자동 구간이 장면을 놓치지 않고, 같은 장면을 두 번 담지 않는지 확인하는 스크립트.

사용:
    python3 tests/clip_span_check.py                      # samples/futsal-sample-2m.mp4
    FHC_REAL=/path/to/video.mp4 python3 tests/clip_span_check.py
    FHC_OLD=/tmp/old.html python3 tests/clip_span_check.py  # 예전 index.html과 나란히 비교

확인하는 것
1. 같은 쿼터의 자동 클립끼리 겹치지 않는다 (겹치면 합친 영상에 같은 장면이 반복됨)
2. 모든 소리 피크(국소 최대)가 어떤 클립 안에 들어 있다 (장면 누락 없음)
3. 클립 시작은 '소리가 커지기 시작한 시점 - 앞 여유' 보다 늦지 않다
4. exportSegments 가 직접 추가한 겹치는 클립도 한 번만 담는다
5. (FHC_EXPORT=1) 실제로 합친 영상 길이 ≈ 선택 구간 총 길이
"""
import asyncio, functools, http.server, json, os, socketserver, sys, threading

from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
REAL = os.environ.get('FHC_REAL', os.path.join(REPO, 'samples', 'futsal-sample-2m.mp4'))
OLD = os.environ.get('FHC_OLD', '')
PORT = int(os.environ.get('FHC_PORT', '8831'))
DO_EXPORT = os.environ.get('FHC_EXPORT', '') == '1'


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


async def run_page(b, page, sens):
    pg = await (await b.new_context(viewport={'width': 1280, 'height': 900})).new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    await pg.goto(f"http://127.0.0.1:{PORT}/{page}")
    await pg.evaluate("localStorage.clear()")
    await pg.set_input_files('#fileInput', REAL)
    await wait_for(pg, "__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
    await pg.evaluate("(s)=>{__fhc.state.sens=s}", sens)
    await pg.evaluate("__fhc.scanAll()")
    await wait_for(pg, "__fhc.state.busy===false && __fhc.state.scanned===true", timeout=300000)
    clips = await pg.evaluate("""__fhc.state.clips.map(c=>({s:+c.start.toFixed(2),e:+c.end.toFixed(2),
        peak:+c.peak.toFixed(2),label:c.label,basis:c.basis}))""")
    return pg, clips, errors


async def main():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=REPO)
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = Q(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old_name = None
    if OLD:
        old_name = '__old_index.html'
        with open(OLD, encoding='utf-8') as fi, open(os.path.join(REPO, old_name), 'w', encoding='utf-8') as fo:
            fo.write(fi.read())
    res, fails = {}, []
    try:
        async with async_playwright() as p:
            b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
            for sens in ("normal", "high"):
                pg, clips, errors = await run_page(b, "index.html", sens)
                # 소리 피크(병합 전 국소 최대 포함)와 onset
                info = await pg.evaluate("""async (sens)=>{
                    const f=__fhc.state.files[0];
                    const ctx=new OfflineAudioContext(1,1,8000);
                    const audio=await ctx.decodeAudioData(await f.file.arrayBuffer());
                    const a=__fhc.analyzeAudio(audio,sens);
                    const raw=[];
                    for(let w=0;w<a.z.length;w++){
                      if(!(a.z[w]>=a.k))continue;
                      const l=w>0?a.z[w-1]:-1e9, r=w<a.z.length-1?a.z[w+1]:-1e9;
                      if(a.z[w]>=l&&a.z[w]>=r) raw.push(w*0.5+0.25);
                    }
                    return {raw, peaks:__fhc.audioPeaks(a,a.k).map(p=>({t:p.time,onset:p.onset,endT:p.endT})),
                            pre:__fhc.state.pre, post:__fhc.state.post};
                }""", sens)
                overlaps = [(a, c) for a, c in zip(clips, clips[1:]) if c['s'] < a['e'] - 0.05]
                missed = [t for t in info['raw'] if not any(c['s'] <= t <= c['e'] for c in clips)]
                # 맞붙은 클립(골 위주에서 담긴/뺀 클립이 나뉜 경우)은 이어진 하나의 범위로 본다
                spans = []
                for c in sorted(clips, key=lambda c: c['s']):
                    if spans and c['s'] <= spans[-1][1] + 0.05:
                        spans[-1][1] = max(spans[-1][1], c['e'])
                    else:
                        spans.append([c['s'], c['e']])
                late = [pk for pk in info['peaks']
                        if not any(a <= max(0, pk['onset'] - info['pre']) + 0.01 and e >= pk['endT'] for a, e in spans)]
                entry = {'clips': clips, 'raw_peaks': info['raw'], 'groups': info['peaks'],
                         'overlaps': len(overlaps), 'missed': missed, 'not_covered': late, 'errors': errors,
                         'total': round(sum(c['e'] - c['s'] for c in clips), 2)}
                if overlaps: fails.append(f"{sens}: 겹치는 자동 클립 {len(overlaps)}쌍")
                if missed: fails.append(f"{sens}: 클립 밖 소리 피크 {missed}")
                if late: fails.append(f"{sens}: onset-앞여유 ~ 마지막 피크를 못 덮는 묶음 {len(late)}개")
                if errors: fails.append(f"{sens}: 콘솔 에러 {errors}")

                if sens == "normal":
                    # 직접 추가처럼 겹치는 클립을 넣어도 합칠 구간은 한 번씩만
                    segs = await pg.evaluate("""(()=>{
                        const fid=__fhc.state.files[0].id;
                        const cl=[{fileId:fid,start:10,end:20},{fileId:fid,start:15,end:25},
                                  {fileId:fid,start:16,end:18},{fileId:fid,start:30,end:35}];
                        return __fhc.exportSegments(cl).map(g=>[g.start,g.end]);
                    })()""")
                    entry['export_segments_demo'] = segs
                    if segs != [[10, 20], [20, 25], [30, 35]]:
                        fails.append(f"exportSegments 결과가 예상과 다름: {segs}")
                    if DO_EXPORT:
                        await pg.evaluate("__fhc.exportVideo()")
                        await wait_for(pg, "!!__fhc.lastBlob() && __fhc.state.busy===false", timeout=400000)
                        await wait_for(pg, "isFinite(document.getElementById('resultVideo').duration)", timeout=20000)
                        dur = await pg.evaluate("document.getElementById('resultVideo').duration")
                        entry['export_duration'] = dur
                        if abs(dur - entry['total']) > max(2.0, entry['total'] * 0.06):
                            fails.append(f"합친 영상 {dur:.1f}초 ≠ 구간 합 {entry['total']}초")
                res[sens] = entry
                await pg.context.close()
                if old_name:
                    pg, clips_old, _ = await run_page(b, old_name, sens)
                    ov = sum(1 for a, c in zip(clips_old, clips_old[1:]) if c['s'] < a['e'] - 0.05)
                    res[sens + '_old'] = {'clips': clips_old, 'overlaps': ov,
                                          'total': round(sum(c['e'] - c['s'] for c in clips_old), 2)}
                    await pg.context.close()
            await b.close()
    finally:
        if old_name:
            os.remove(os.path.join(REPO, old_name))
        srv.shutdown()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
