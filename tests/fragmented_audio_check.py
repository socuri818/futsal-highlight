"""쪼개 저장된 MP4(moof + mdat 반복, fragmented)에서 오디오만 뽑아 읽는지 확인.

편집 앱·일부 녹화 앱이 내보내는 형식이다. 예전에는 'fragmented'로 실패했고, 350MB가 넘으면
통째로 읽는 대체 경로도 막혀 'too-large'로 건너뛰었다 (2026-12-16 아이폰 Safari 제보).

ffmpeg로 샘플 영상을 여러 방식으로 쪼개 저장해 다음을 본다.
- default-base-is-moof / 명시적 base-data-offset / 오디오·영상 별도 moof / MOV 컨테이너
- 350MB가 넘는 fragmented MP4 (약 440MB, 20분) — 추출 경로로 끝까지 읽히는지
- 각 파일: 추출 성공(fragmented=true), 디코딩 길이 ≈ ffprobe 길이, 원본과 같은 피크 시각
- 끝이 잘린 파일(전송·편집 중 끊김, 2026-12-16 'extract:bad-chunk' 제보): 일반(moov 앞)·fragmented·
  350MB 초과 fragmented를 잘라도 남아 있는 앞부분만큼 추출·디코딩(kept < 1, 원본 대비 길이 비율 ≈ 남긴 비율)된다.
  일반 MP4를 10%에서 자르면(샘플 표의 80% 이상이 사라짐) 위치 정보가 붙은 bad-chunk 로 실패한다

사용:
    python3 tests/fragmented_audio_check.py      # 픽스처는 FHC_FRAG_DIR(기본 /tmp/futsal-frag)에 만든다
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading

from playwright.async_api import async_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.environ.get('FHC_REAL', os.path.join(REPO, 'samples', 'futsal-sample-2m.mp4'))
FIX = os.environ.get('FHC_FRAG_DIR', '/tmp/futsal-frag')
PORT = int(os.environ.get('FHC_PORT', '8877'))

VARIANTS = [
    ('a_basemoof.mp4', ['-movflags', 'frag_keyframe+empty_moov+default_base_moof']),
    ('b_explicit.mp4', ['-movflags', 'frag_keyframe+empty_moov']),
    ('c_separate.mp4', ['-movflags', 'frag_keyframe+empty_moov+separate_moof', '-frag_duration', '1000000']),
    ('d_mov.mov', ['-f', 'mov', '-movflags', 'frag_keyframe+empty_moov']),
]


class Q(socketserver.TCPServer):
    allow_reuse_address = True


def make():
    os.makedirs(FIX, exist_ok=True)
    out = []
    for name, args in VARIANTS:
        dst = os.path.join(FIX, name)
        if not os.path.exists(dst):
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', SRC, '-c', 'copy'] + args + [dst], check=True)
        out.append(dst)
    big = os.path.join(FIX, 'big_frag.mp4')
    if not os.path.exists(big):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-stream_loop', '9', '-i', SRC, '-c', 'copy',
                        '-movflags', 'frag_keyframe+empty_moov+default_base_moof', big], check=True)
    out.append(big)
    fast = os.path.join(FIX, 'fast.mp4')
    if not os.path.exists(fast):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', SRC, '-c', 'copy', '-movflags', '+faststart', fast], check=True)
    return out


def truncs():
    """(경로, 기대: 'partial' | 'fail') — 원본 바이트 앞부분만 남긴 파일"""
    out = []
    for src, frac, want in [('fast.mp4', 0.7, 'partial'), ('a_basemoof.mp4', 0.7, 'partial'),
                            ('big_frag.mp4', 0.85, 'partial'), ('a_basemoof.mp4', 0.1, 'partial'),
                            ('fast.mp4', 0.1, 'fail')]:
        dst = os.path.join(FIX, f"cut{int(frac * 100)}_{src}")
        if not os.path.exists(dst):
            n = int(os.path.getsize(os.path.join(FIX, src)) * frac)
            with open(os.path.join(FIX, src), 'rb') as fi, open(dst, 'wb') as fo:
                left = n
                while left > 0:
                    chunk = fi.read(min(left, 8 << 20))
                    if not chunk:
                        break
                    fo.write(chunk); left -= len(chunk)
        out.append((dst, frac, want))
    return out


def probe(path):
    return float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                          '-of', 'csv=p=0', path]).decode().strip())


async def main():
    files = [SRC] + make()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=REPO)
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = Q(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res, fails = [], []
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await (await b.new_context()).new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
        ref_peaks = None
        for path in files:
            await pg.set_input_files('#fileInput', [])
            await pg.evaluate("__fhc.state.files=[]")
            await pg.set_input_files('#fileInput', path)
            await pg.wait_for_function("__fhc.state.files.length===1", timeout=60000)
            r = await pg.evaluate("""async ()=>{
                const f=__fhc.state.files[0].file;
                const t0=performance.now();
                let ex;
                try { ex=await __fhc.extractAudioOnlyMp4(f); }
                catch(e){ return {error:e.code||String(e)}; }
                const d=await __fhc.decodeAudioFile(f);
                const peaks=__fhc.detectPeaks(d.audio,'normal').map(p=>+p.time.toFixed(2));
                const out={size:f.size, fragmented:ex.fragmented, extracted:ex.blob.size, samples:ex.chunks,
                           method:d.stats.method, dur:+d.audio.duration.toFixed(2), peaks:peaks,
                           ms:Math.round(performance.now()-t0)};
                d.release();
                return out;
            }""")
            r['name'] = os.path.basename(path)
            r['probe'] = round(probe(path), 2)
            res.append(r)
            if 'error' in r:
                fails.append(f"{r['name']}: 추출 실패 {r['error']}"); continue
            if path != SRC and not r['fragmented']:
                fails.append(f"{r['name']}: fragmented 경로를 타지 않음")
            if r['method'] != 'extract':
                fails.append(f"{r['name']}: 추출본이 아닌 {r['method']}로 디코딩")
            if abs(r['dur'] - r['probe']) > 1.0:
                fails.append(f"{r['name']}: 길이 {r['dur']} ≠ ffprobe {r['probe']}")
            if path == SRC:
                ref_peaks = r['peaks']
            elif 'big' not in path and ref_peaks is not None:
                if len(r['peaks']) != len(ref_peaks) or any(abs(x - y) > 0.6 for x, y in zip(r['peaks'], ref_peaks)):
                    fails.append(f"{r['name']}: 피크 {r['peaks']} ≠ 원본 {ref_peaks}")
        for path, frac, want in truncs():
            await pg.evaluate("__fhc.state.files=[]")
            await pg.set_input_files('#fileInput', path)
            await pg.wait_for_function("__fhc.state.files.length===1", timeout=60000)
            r = await pg.evaluate("""async ()=>{
                const f=__fhc.state.files[0].file;
                try {
                  const ex=await __fhc.extractAudioOnlyMp4(f);
                  const d=await __fhc.decodeAudioFile(f);
                  const o={kept:+ex.kept.toFixed(3), cut:ex.cutInfo, dur:+d.audio.duration.toFixed(2), method:d.stats.method,
                           statsKept:d.stats.kept};
                  d.release(); return o;
                } catch(e){ return {error:e.code||String(e), info:e.info||''}; }
            }""")
            r['name'] = os.path.basename(path)
            res.append(r)
            if want == 'partial':
                full = probe(os.path.join(FIX, r['name'].split('_', 1)[1]))
                if 'error' in r:
                    fails.append(f"{r['name']}: 잘린 파일인데 실패 {r}")
                elif not (r['kept'] < 1 and abs(r['dur'] / full - frac) < 0.12 and r['method'] == 'extract'):
                    fails.append(f"{r['name']}: 앞부분 추출 결과 이상 {r} (전체 {full:.1f}초)")
            elif r.get('error') != 'bad-chunk' or 'stbl' not in r.get('info', ''):
                fails.append(f"{r['name']}: 위치 정보가 붙은 bad-chunk 가 아님 {r}")
        if errors:
            fails.append(f"페이지 에러 {errors}")
        await b.close()
    srv.shutdown()
    for r in res:
        print(json.dumps({k: v for k, v in r.items() if k != 'peaks'}, ensure_ascii=False), 'peaks', len(r.get('peaks', [])))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
