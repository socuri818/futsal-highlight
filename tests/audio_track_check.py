"""오디오 트랙 고르기 회귀 테스트 — 2026-12-19 "IMG_4503.MOV (소리를 읽지 못함 · decode-failed · offline:EncodingError,audio:EncodingError)"

최신 아이폰은 공간 음향으로 찍으면 첫 오디오 트랙이 APAC(브라우저가 못 푸는 애플 코덱), 그 뒤가 AAC다.
ffmpeg 는 APAC 를 만들 수 없으므로 ALAC 트랙을 만든 뒤 moov 안의 'alac' 을 'apac' 으로 바꿔 흉내 낸다.
  spatial_like.mov — [apac, mp4a] : 소리를 읽어야 한다 (예전: decode-failed)
  apac_only.mov    — [apac]       : 실패하되 이유가 '공간 음향(APAC)' 으로 나와야 한다

    python3 tests/audio_track_check.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(ROOT, 'samples', 'futsal-sample-2m.mp4')
OUT = os.environ.get('FHC_OUT', '/tmp/futsal-test')
PORT = int(os.environ.get('FHC_PORT', '8883'))


def make(name, audio_args):
    os.makedirs(OUT, exist_ok=True)
    p = os.path.join(OUT, name)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', SAMPLE, '-t', '40'] + audio_args + [p], check=True)
    b = bytearray(open(p, 'rb').read())
    j = b.find(b'alac', b.find(b'moov'))
    while j != -1:
        b[j:j + 4] = b'apac'
        j = b.find(b'alac', j + 4)
    open(p, 'wb').write(b)
    return p


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


async def main():
    # 실제 아이폰처럼 AAC 트랙은 '꺼짐' + 같은 대체 그룹으로 (APAC 가 기본 트랙)
    spatial = make('spatial_like.mov', ['-map', '0:v', '-map', '0:a', '-map', '0:a', '-c:v', 'copy', '-c:a:0', 'alac', '-c:a:1', 'aac',
                                        '-disposition:a:0', 'default', '-disposition:a:1', '0'])
    only = make('apac_only.mov', ['-map', '0:v', '-map', '0:a', '-c:v', 'copy', '-c:a', 'alac'])
    srv = socketserver.TCPServer(('127.0.0.1', PORT), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res = {}
    try:
        async with async_playwright() as p:
            b = await p.chromium.launch(args=['--no-sandbox'])
            ctx = await b.new_context()
            await ctx.route("**://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
            await ctx.route("**://fonts.gstatic.com/**", lambda r: r.fulfill(status=204, body=""))
            pg = await ctx.new_page()
            await pg.goto('http://127.0.0.1:%d/index.html' % PORT)
            await pg.wait_for_timeout(300)
            await pg.set_input_files('#fileInput', [spatial, only])
            await pg.wait_for_function("__fhc.state.files.length===2", timeout=30000)
            # 떼어 낸 AAC 트랙은 켜짐(0x7)·대체 그룹 0·tref 없음이어야 한다 (Safari 가 꺼진 트랙을 거부, 2026-12-19 IMG_4505)
            res['tkhd'] = await pg.evaluate("""async () => { const ex = await __fhc.extractAudioOnlyMp4(__fhc.state.files[0].file, 0);
                const u = new Uint8Array(await ex.blob.arrayBuffer()); let s = '';
                for (let i = 0; i < Math.min(u.length, 60000); i++) s += String.fromCharCode(u[i]);
                const k = s.indexOf('tkhd'), v = u[k + 4], a = k + 4 + (v ? 46 : 34);
                return { flags: u[k + 7], alt: (u[a] << 8) | u[a + 1], tref: s.indexOf('tref') >= 0 }; }""")
            res['spatial'] = await pg.evaluate("""async () => { const f = __fhc.state.files[0];
                try { const d = await __fhc.decodeAudioFile(f.file); const o = { ok: true, dur: d.audio.duration, codec: d.stats.codec, tracks: d.stats.tracks }; d.release(); return o; }
                catch (e) { return { ok: false, code: e.code || e.name, detail: e.detail }; } }""")
            # 전체 분석 → 3단계 안내 문구
            await pg.evaluate("__fhc.state.files.splice(0, 1)")
            await pg.evaluate("__fhc.scanAll()")
            await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=120000)
            res['only_note'] = await pg.evaluate("document.getElementById('candNote').textContent")
            await b.close()
    finally:
        srv.shutdown()
        srv.server_close()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    fails = []
    sp = res['spatial']
    if not sp.get('ok') or sp.get('codec') != 'mp4a' or not (sp.get('dur', 0) > 35):
        fails.append('APAC+AAC 영상의 소리를 읽지 못함 %s' % sp)
    tk = res['tkhd']
    if (tk['flags'] & 7) != 7 or tk['alt'] != 0 or tk['tref']:
        fails.append('떼어 낸 AAC 트랙이 켜지지 않음 %s' % tk)
    if '공간 음향(APAC)' not in res['only_note']:
        fails.append('APAC 전용 영상 안내에 이유가 없음: %s' % res['only_note'])
    print('ALL PASS' if not fails else 'FAIL\n- ' + '\n- '.join(fails))
    sys.exit(1 if fails else 0)


asyncio.run(main())
