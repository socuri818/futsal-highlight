"""실제 풋살 영상으로 피크 검출 감도별 결과를 확인하는 스크립트.

사용:
    FHC_REAL=/workspace/attachments/.../xxx.mp4 python3 tests/real_video_check.py

- /workspace 루트를 로컬 서버로 열고, 실제 index.html 화면에서 '하이라이트 자동 찾기'를
  감도별(민감/보통/큰 환호만)로 실행해 잡힌 후보 시각을 출력합니다.
- detectPeaks()를 직접 호출한 결과도 함께 출력해 UI 상태와 대조합니다.
"""
import asyncio, http.server, socketserver, threading, os, functools, json

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '')
PORT = int(os.environ.get('FHC_PORT', '8823'))
SHOT = os.environ.get('FHC_SHOT', '/workspace/tmp-fh/real-clips.png')


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=180000, step=200):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def peaks_for(pg, sens):
    """현재 등록된 첫 파일을 디코딩해 감도별 피크 목록을 돌려준다."""
    return await pg.evaluate(
        """async (sens) => {
            const f = __fhc.state.files[0];
            const buf = await f.file.arrayBuffer();
            const ctx = new OfflineAudioContext(1, 1, 8000);
            const audio = await ctx.decodeAudioData(buf);
            const peaks = __fhc.detectPeaks(audio, sens);
            return {dur: audio.duration, peaks: peaks.map(p => ({
                t: +p.time.toFixed(2), loud: +p.loud.toFixed(2), norm: +p.norm.toFixed(3)}))};
        }""", sens)


async def main():
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        ctx = await b.new_context(viewport={'width': 1280, 'height': 900})
        pg = await ctx.new_page()
        errors = []
        pg.on("console", lambda m: errors.append(["console:" + m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(["pageerror", str(e)]))
        url = f"http://127.0.0.1:{PORT}/futsal-highlight/index.html"
        await pg.goto(url)
        await pg.wait_for_timeout(400)
        await pg.set_input_files('#fileInput', REAL)
        ok = await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        out['upload_ok'] = ok
        out['file'] = os.path.basename(REAL)
        out['duration'] = await pg.evaluate("__fhc.state.files[0].duration")

        out['direct'] = {}
        for sens in ('high', 'normal', 'low'):
            out['direct'][sens] = await peaks_for(pg, sens)

        out['ui'] = {}
        for sens in ('normal', 'high', 'low'):
            await pg.click('.tab[data-go="2"]')  # 단계별 탭 UI: 분석 단계로
            await pg.wait_for_timeout(150)
            await pg.click(f'[data-sens="{sens}"]')
            await pg.wait_for_timeout(120)
            await pg.click('#scanBtn')
            ok = await wait_for(pg, "__fhc.state.busy===false && __fhc.state.clips.length>0", timeout=120000)
            clips = await pg.evaluate(
                "JSON.parse(JSON.stringify(__fhc.state.clips.map(c=>({peak:+c.peak.toFixed(2),start:+c.start.toFixed(2),end:+c.end.toFixed(2),label:c.label,norm:+c.strength.toFixed(2)}))))")
            out['ui'][sens] = {'ok': ok, 'count': len(clips), 'clips': clips,
                               'hint': await pg.inner_text('#scanHint')}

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
