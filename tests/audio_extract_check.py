"""오디오 스트리밍 추출기(extractAudioOnlyMp4) 점검.

ffmpeg 로 작은 픽스처를 만들어 다음을 확인한다.
- moov 가 앞(faststart) / 뒤(기본) 에 있는 MP4
- .mov (아이폰 저장 형식과 같은 컨테이너)
- stco → co64(64비트 오프셋) 로 바꾼 MP4
- WebM (추출 불가 → 350MB 이하이므로 예전 arrayBuffer 방식으로 폴백)
- MP4 가 아닌 400MB 파일 (350MB 초과 → arrayBuffer() 호출 없이 안전하게 중단)

사용:
    export LD_LIBRARY_PATH=/workspace/tmp-fh/libs   # 이 환경에서 필요할 수 있음
    python3 tests/audio_extract_check.py
"""
import asyncio, http.server, socketserver, threading, os, functools, json, struct, subprocess, sys
from playwright.async_api import async_playwright

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.environ.get('FHC_EXTRACT_DIR', '/tmp/futsal-extract')
PORT = int(os.environ.get('FHC_PORT', '8871'))
DUR = 12


class Q(socketserver.TCPServer):
    allow_reuse_address = True


CONT = {b'moov': 1, b'trak': 1, b'mdia': 1, b'minf': 1, b'stbl': 1}


def boxes(buf, a, b):
    out, p = [], a
    while p + 8 <= b:
        size = struct.unpack('>I', buf[p:p + 4])[0]
        typ = buf[p + 4:p + 8]
        head = 24 if typ == b'uuid' else 8
        if size == 1:
            size = struct.unpack('>Q', buf[p + 8:p + 16])[0]
            head = 16
        elif size == 0:
            size = b - p
        out.append({'t': typ, 's': p, 'h': head, 'sz': size})
        p += size
    return out


def to_co64(buf, a, b):
    out, n = bytearray(), 0
    for bx in boxes(buf, a, b):
        body = buf[bx['s'] + bx['h']:bx['s'] + bx['sz']]
        if bx['t'] == b'stco':
            cnt = struct.unpack('>I', body[4:8])[0]
            offs = struct.unpack('>%dI' % cnt, body[8:8 + 4 * cnt])
            pay = body[:4] + struct.pack('>I', cnt) + b''.join(struct.pack('>Q', o) for o in offs)
            out += struct.pack('>I', 8 + len(pay)) + b'co64' + pay
            n += 1
        elif bx['t'] in CONT:
            inner, c = to_co64(buf, bx['s'] + bx['h'], bx['s'] + bx['sz'])
            out += struct.pack('>I', 8 + len(inner)) + bx['t'] + inner
            n += c
        else:
            out += buf[bx['s']:bx['s'] + bx['sz']]
    return bytes(out), n


def patch_co64(src, dst):
    buf = open(src, 'rb').read()
    out, total = bytearray(), 0
    for bx in boxes(buf, 0, len(buf)):
        if bx['t'] == b'moov':
            inner, c = to_co64(buf, bx['s'] + bx['h'], bx['s'] + bx['sz'])
            total += c
            out += struct.pack('>I', 8 + len(inner)) + b'moov' + inner
        else:
            out += buf[bx['s']:bx['s'] + bx['sz']]
    open(dst, 'wb').write(bytes(out))
    return total


def ffmpeg(args):
    subprocess.run(["ffmpeg", "-y"] + args, check=True, capture_output=True)


def fixtures():
    os.makedirs(FIX, exist_ok=True)
    base = [("-f", "lavfi", "-i", f"testsrc=s=640x360:r=15:d={DUR}"),
            ("-f", "lavfi", "-i", f"sine=f=700:d={DUR}"),
            ("-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p"),
            ("-c:a", "aac", "-b:a", "128k", "-shortest")]
    flat = [x for pair in base for x in pair]
    ffmpeg(flat + ["-movflags", "+faststart", os.path.join(FIX, "fast.mp4")])
    ffmpeg(flat + [os.path.join(FIX, "tail.mp4")])
    ffmpeg(flat + ["-f", "mov", os.path.join(FIX, "clip.mov")])
    ffmpeg(flat + ["-c:v", "libvpx", "-b:v", "300k", "-c:a", "libopus",
                   os.path.join(FIX, "clip.webm")])
    # co64 픽스처는 moov 가 파일 뒤에 있는 tail.mp4 로 만든다 (moov 가 앞이면
    # moov 크기가 커지면서 mdat 위치가 밀려 원본 오프셋이 어긋난다)
    n = patch_co64(os.path.join(FIX, "tail.mp4"), os.path.join(FIX, "co64.mp4"))
    return n


SHIM = """
async ({url, name}) => {
  const r0 = await fetch(url);
  const blob = await r0.blob();
  window.__fx = new File([blob], name, {type: 'video/mp4'});
  return {size: blob.size};
}
"""

RUN = """
async ({call}) => {
  const f = window.__fx;
  const t0 = performance.now();
  if (call === 'guard') {
    // 400MB 인 것처럼 보이는 MP4 아닌 파일 — 실제로는 8바이트만 있다
    const fake = {name: 'huge.bin', size: 400 * 1024 * 1024, type: 'video/mp4',
      arrayBuffer: async () => { window.__ab = (window.__ab||0)+1; return new ArrayBuffer(8); },
      slice: () => ({arrayBuffer: async () => { window.__reads = (window.__reads||0)+1;
        return new Uint8Array([1,2,3,4,5,6,7,8]).buffer; }})};
    try { const d = await __fhc.decodeAudioFile(fake); d.release(); return {ok: false, note: 'should not decode'}; }
    catch (e) { return {ok: true, err: String(e && e.code), reads: window.__reads || 0,
                        wholeFileReads: window.__ab || 0}; }
  }
  try {
    const r = await __fhc.extractAudioOnlyMp4(f);
    const d = await __fhc.decodeAudioFile(f);
    const out = {ok: true, input: f.size, extracted: r.blob.size, audioBytes: r.audioBytes,
                 chunks: r.chunks, codec: r.codec, sr: r.sampleRate, ch: r.channels,
                 ms: r.ms, dur: +d.audio.duration.toFixed(2), method: d.stats.method,
                 extractErr: null};
    d.release();
    return out;
  } catch (e) {
    const d = await __fhc.decodeAudioFile(f).catch((x) => ({audio: null, stats: {method: 'fail', reason: String(x && x.code)}}));
    const out = {ok: false, err: String(e && e.code), method: d.stats && d.stats.method,
                 reason: d.stats && d.stats.reason,
                 dur: d.audio ? +d.audio.duration.toFixed(2) : null};
    if (d.release) d.release();
    return out;
  }
}
"""


async def main():
    n = fixtures()
    Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="/")
    srv = Q(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = {'co64_boxes': n, 'cases': {}, 'expect_dur': DUR}
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={'width': 390, 'height': 844})
        pg = await ctx.new_page()
        errs = []
        pg.on("console", lambda m: errs.append([m.type, m.text]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errs.append(["pageerror", str(e)]))
        await pg.goto(f"http://127.0.0.1:{PORT}{APP}/index.html")
        await pg.wait_for_timeout(300)

        cases = [('fast.mp4', 'extract'), ('tail.mp4', 'extract'), ('clip.mov', 'extract'),
                 ('co64.mp4', 'extract'), ('clip.webm', 'fallback')]
        for name, want in cases:
            await pg.evaluate(SHIM, {'url': f'{FIX}/{name}', 'name': name})
            r = await pg.evaluate(RUN, {'call': 'extract'})
            r['want_method'] = want
            # 추출본은 '오디오 바이트 + 헤더' 정도여야 한다 (영상이 섞이면 실패)
            r['pass'] = (r.get('method') == want if name == 'clip.webm' else
                         (r.get('method') == want
                          and 0 < r.get('extracted', 0) <= r.get('audioBytes', 0) + 8192))
            if name != 'clip.webm':
                r['pass'] = bool(r['pass']) and abs((r.get('dur') or 0) - DUR) < 0.6
            out['cases'][name] = r
            print(name, json.dumps(r, ensure_ascii=False))

        g = await pg.evaluate(RUN, {'call': 'guard'})
        g['pass'] = (bool(g.get('ok')) and g.get('err') == 'too-large'
                     and g.get('wholeFileReads', 1) == 0)
        out['cases']['400MB non-mp4'] = g
        print('guard', json.dumps(g, ensure_ascii=False))

        out['audio_stats'] = await pg.evaluate("__fhc.audioStats()")
        out['errors'] = errs
        await ctx.close()
        await b.close()
    srv.shutdown()
    out['pass'] = all(c.get('pass') for c in out['cases'].values()) and not out['errors']
    out['RESULT'] = 'ALL PASS' if out['pass'] else 'FAIL'
    print(json.dumps(out, ensure_ascii=False, indent=2))

asyncio.run(main())
