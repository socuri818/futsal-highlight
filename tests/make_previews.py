"""README·미리보기용 스크린샷(preview-mobile.png / preview-desktop.png)을 만든다.

실제 풋살 영상으로 3단계(후보) 화면 + 카드 안 인라인 재생을 찍는다.

사용:
    FHC_REAL=/workspace/attachments/<날짜>/<영상>.mp4 python3 tests/make_previews.py

- 실제 영상이 없으면 아무것도 바꾸지 않고 안내만 출력한다.
- 결과물은 저장소 루트의 preview-mobile.png(390×844), preview-desktop.png(1280×800).
"""
import asyncio, http.server, socketserver, threading, os, functools

from playwright.async_api import async_playwright

ROOT = os.environ.get('FHC_ROOT', '/workspace')
REAL = os.environ.get('FHC_REAL', '')
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get('FHC_PORT', '8831'))


class Q(socketserver.TCPServer):
    allow_reuse_address = True


async def wait_for(pg, expr, timeout=300000, step=200):
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout / 1000
    while loop.time() < end:
        if await pg.evaluate(expr):
            return True
        await pg.wait_for_timeout(step)
    return False


async def shoot(browser, vp, out_path):
    ctx = await browser.new_context(viewport=vp, device_scale_factor=2 if vp['width'] < 600 else 1,
                                    is_mobile=vp['width'] < 600, has_touch=vp['width'] < 600)
    pg = await ctx.new_page()
    await pg.goto(f"http://127.0.0.1:{PORT}/futsal-highlight/index.html")
    await pg.wait_for_timeout(400)
    await pg.click('.tab[data-go="1"]')
    await pg.set_input_files('#fileInput', REAL)
    await wait_for(pg, "window.__fhc && __fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
    await pg.click('#toStep2')
    await pg.wait_for_timeout(200)
    await pg.click('.roi-head .switch')
    await wait_for(pg, "__fhc.state.roi.on===true && document.getElementById('roiCanvas').width>320")
    await pg.click('#roiPreset')
    await pg.wait_for_timeout(600)
    await pg.click('#scanBtn')
    await wait_for(pg, "__fhc.state.busy===false && __fhc.state.scanned===true")
    await pg.wait_for_timeout(400)
    # 3단계에서 첫 후보를 카드 안에서 재생한 대표 화면
    await pg.click('.clip:first-child [data-act="play"]')
    await pg.wait_for_timeout(3200)
    await pg.screenshot(path=out_path, full_page=True)
    await ctx.close()
    print('saved', out_path)


async def main():
    if not REAL or not os.path.exists(REAL):
        print('FHC_REAL 실제 영상 경로가 필요합니다 — 미리보기를 바꾸지 않았어요.')
        return
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        await shoot(b, {'width': 390, 'height': 844}, os.path.join(APP, 'preview-mobile.png'))
        await shoot(b, {'width': 1280, 'height': 800}, os.path.join(APP, 'preview-desktop.png'))
        await b.close()
    srv.shutdown()

asyncio.run(main())
