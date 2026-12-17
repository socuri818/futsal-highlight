"""AI 골 확인(Claude API) 흐름 확인 — 실제 API 대신 브라우저에서 요청을 가로채 가짜 답을 준다.

진짜 Claude 판정 품질은 여기서 보지 않는다(키·네트워크 없음). 보는 것은 앱 쪽 동작이다.
  1) 요청 모양: POST https://api.anthropic.com/v1/messages, 헤더(x-api-key, anthropic-version,
     anthropic-dangerous-direct-browser-access), 모델, 사진(image/jpeg base64, 768px 폭, 8~18장),
     사진마다 앞에 붙는 't=…s' 시각
  2) 판정 반영: 가짜 API는 사진 시각이 1:00~1:03(샘플의 실제 골)을 덮을 때만 goal=true,
     편집점 start 55 / end 70 을 돌려준다 → 담긴 클립은 그것 하나, 54~71초, 라벨 '⚽ 골 (AI)', 이유 표시
  3) 429(바쁨) 한 번 뒤 재시도로 성공
  4) 401(키 오류) → AI 확인을 멈추고 안내, 남은 후보는 소리·골대(골 위주) 기준으로 판단
  5) 키 저장(localStorage)·키 지우기 버튼

사용:
    python3 tests/ai_review_check.py
"""
import asyncio, base64, functools, http.server, json, os, socketserver, sys, threading

from playwright.async_api import async_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(REPO, 'samples', 'futsal-sample-2m.mp4')
PORT = int(os.environ.get('FHC_PORT', '8871'))
API = 'https://api.anthropic.com/v1/messages'


class Q(socketserver.TCPServer):
    allow_reuse_address = True


def jpeg_size(b):
    """JPEG 바이트에서 (폭, 높이)"""
    i = 2
    while i < len(b):
        if b[i] != 0xFF:
            i += 1; continue
        m = b[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(b[i + 7:i + 9], 'big'), int.from_bytes(b[i + 5:i + 7], 'big')
        i += 2 + int.from_bytes(b[i + 2:i + 4], 'big')
    return None


async def main():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=REPO)
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = Q(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    res, fails = {'requests': []}, []
    mode = {'kind': 'ok', 'busy_once': True}

    async def fake_api(route):
        req = route.request
        h = req.headers
        body = json.loads(req.post_data or '{}')
        content = body['messages'][0]['content']
        imgs = [c for c in content if c['type'] == 'image']
        stamps = [float(c['text'][2:-1]) for c in content if c['type'] == 'text' and c['text'].startswith('t=')]
        sizes = [jpeg_size(base64.b64decode(c['source']['data'])) for c in imgs]
        res['requests'].append({
            'method': req.method, 'key': h.get('x-api-key'), 'ver': h.get('anthropic-version'),
            'cors': h.get('anthropic-dangerous-direct-browser-access'), 'model': body.get('model'),
            'n_img': len(imgs), 'types': sorted({c['source']['media_type'] for c in imgs}),
            'sizes': sorted(set(sizes)), 'stamps': (stamps[0], stamps[-1]) if stamps else None,
            'stamp_per_img': len(stamps) == len(imgs)})
        cors = {'access-control-allow-origin': '*'}
        if mode['kind'] == 'auth':
            return await route.fulfill(status=401, headers=cors, content_type='application/json',
                                       body=json.dumps({'type': 'error', 'error': {'type': 'authentication_error', 'message': 'invalid x-api-key'}}))
        if mode['busy_once']:
            mode['busy_once'] = False
            return await route.fulfill(status=429, headers=cors, content_type='application/json',
                                       body=json.dumps({'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'slow down'}}))
        lo, hi = (stamps[0], stamps[-1]) if stamps else (0, 0)
        goal = lo <= 60 and hi >= 63
        ans = {'goal': goal, 'confidence': 0.9 if goal else 0.85, 'goal_time': 61.5 if goal else None,
               'start': 55 if goal else lo + 2, 'end': 70 if goal else hi - 2,
               'reason': '왼쪽 골대에 공이 들어가고 선수들이 모여 세리머니해요' if goal else '슛 없이 환호만 있어요'}
        text = '```json\n' + json.dumps(ans, ensure_ascii=False) + '\n```'
        await route.fulfill(status=200, headers=cors, content_type='application/json',
                            body=json.dumps({'content': [{'type': 'thinking', 'thinking': '...'},
                                                         {'type': 'text', 'text': text}]}))

    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context()
        pg = await ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.route(API, fake_api)
        await pg.goto(f"http://127.0.0.1:{PORT}/index.html")
        await pg.evaluate("localStorage.clear()")
        await pg.reload()
        await pg.set_input_files('#fileInput', SAMPLE)
        await pg.wait_for_function("__fhc.state.files.length===1 && __fhc.state.files[0].duration>0")
        await pg.click('#toStep2')
        # 설정 UI: 토글 → 키 입력 → 저장
        await pg.click('label.switch:has(#aiToggle)')
        await pg.fill('#aiKey', 'sk-ant-test-123')
        res['saved'] = await pg.evaluate("JSON.parse(localStorage.getItem('fhc_ai_v1'))")
        res['scan_label'] = (await pg.inner_text('#scanBtn')).strip()
        if not (res['saved'] and res['saved']['on'] and res['saved']['key'] == 'sk-ant-test-123'
                and res['saved']['model'] == 'claude-sonnet-5-5' and 'AI' in res['scan_label']):
            fails.append(f"설정 저장/버튼 이름이 다름 {res['saved']} {res['scan_label']}")

        # 1~3) 정상 + 429 한 번
        await pg.evaluate("__fhc.scanAll()")
        await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=600000)
        clips = await pg.evaluate("""__fhc.state.clips.map(c => ({s:+c.start.toFixed(1), e:+c.end.toFixed(1),
            inc:c.included, label:c.label, ai: c.ai ? {goal:c.ai.goal, conf:c.ai.confidence} : null, err:c.aiErr||null}))""")
        note = await pg.inner_text('#candNote')
        why = await pg.evaluate("[...document.querySelectorAll('#clipArea .ai-why')].map(e=>e.textContent)")
        res['ok'] = {'clips': clips, 'note': note, 'why': why}
        reqs = res['requests']
        if not reqs:
            fails.append("API 요청이 없음")
        else:
            r0 = reqs[0]
            if not (r0['method'] == 'POST' and r0['key'] == 'sk-ant-test-123' and r0['ver'] == '2023-06-01'
                    and r0['cors'] == 'true' and r0['model'] == 'claude-sonnet-5-5'):
                fails.append(f"요청 헤더/모델이 다름 {r0}")
            if not all(8 <= r['n_img'] <= 18 and r['types'] == ['image/jpeg'] and r['stamp_per_img']
                       and all(sz and sz[0] == 768 for sz in r['sizes']) for r in reqs):
                fails.append(f"사진 수/형식/크기가 다름 {reqs}")
        inc = [c for c in clips if c['inc']]
        if not (len(inc) == 1 and inc[0]['label'] == '⚽ 골 (AI)' and inc[0]['s'] == 54 and inc[0]['e'] == 71):
            fails.append(f"AI 판정 반영이 다름 {inc}")
        if any(c['err'] for c in clips):
            fails.append(f"429 재시도 후에도 실패한 후보 {clips}")
        if not ('AI가 후보' in note and '골 1개' in note):
            fails.append(f"안내 문구가 다름 {note}")
        if not any('세리머니' in w and '90%' in w for w in why):
            fails.append(f"카드에 AI 이유가 안 보임 {why}")

        # 4) 401 → 멈춤 + 골 위주 기준으로 대체
        mode['kind'] = 'auth'
        n_before = len(reqs)
        await pg.evaluate("__fhc.state.clips = []")
        await pg.evaluate("__fhc.scanAll()")
        await pg.wait_for_function("__fhc.state.busy===false && __fhc.state.scanned===true", timeout=600000)
        clips2 = await pg.evaluate("__fhc.state.clips.map(c => ({s:+c.start.toFixed(1), e:+c.end.toFixed(1), inc:c.included, label:c.label, err:c.aiErr||null}))")
        note2 = await pg.inner_text('#candNote')
        res['auth'] = {'clips': clips2, 'note': note2, 'requests': len(reqs) - n_before}
        if not ('AI 확인을 멈췄어요' in note2 and 'API 키' in note2):
            fails.append(f"키 오류 안내가 없음 {note2}")
        if (len(reqs) - n_before) > 3:
            fails.append(f"키 오류 뒤에도 요청을 계속 보냄 ({len(reqs) - n_before}개)")
        inc2 = [c for c in clips2 if c['inc']]
        if not (len(inc2) == 1 and inc2[0]['s'] <= 60 and inc2[0]['e'] >= 63):
            fails.append(f"키 오류 때 골 위주 기준으로 대체되지 않음 {clips2}")

        # 5) 키 지우기
        await pg.evaluate("__fhc.setStep(2)")
        await pg.click('#aiForget')
        res['after_forget'] = await pg.evaluate("JSON.parse(localStorage.getItem('fhc_ai_v1'))")
        if res['after_forget']['key'] != '' or await pg.input_value('#aiKey') != '':
            fails.append(f"키 지우기가 동작하지 않음 {res['after_forget']}")
        if errors:
            fails.append(f"페이지 에러 {errors}")
        await b.close()
    srv.shutdown()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("ALL PASS" if not fails else "FAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    asyncio.run(main())
