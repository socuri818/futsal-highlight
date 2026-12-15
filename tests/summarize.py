import json, subprocess, sys, os

path = sys.argv[1]
d = json.load(open(path))
ok_all = True
keys = ['upload_ok', 'scan_ok', 'q1_peak_ok', 'q2_peak_ok', 'roi_on', 'roi_drag_ok', 'roi_delete_ok',
        'roi_preset_ok', 'off_scan_ok', 'off_peaks_match', 'off_all_audio_basis', 'off_motion_z_none',
        'preview_in_range', 'preview_stops_at_end', 'export_ok', 'result_not_empty', 'result_playable', 'download_ok']

for name in ('desktop', 'mobile'):
    m = d[name]
    fails = [k for k in keys if not m.get(k)]
    errs = m.get('errors') or []
    if fails or errs:
        ok_all = False
    print(f"\n[{name}] {'PASS' if not fails and not errs else 'FAIL'}")
    print(f"  파일: {[f['name'] + ' ' + str(round(f['dur'],1)) + 's' for f in m['files']]}")
    print(f"  기본 여유 앞뒤: {m['default_pre_post']} → 시험용 {m['pre_post']}")
    print(f"  피크 Q1 {m['q1_peaks_got']} (실제 {m['q1_peaks_want']}) / Q2 {m['q2_peaks_got']} (실제 {m['q2_peaks_want']})")
    print(f"  골대 영역: 캔버스 {m.get('roi_canvas_size')} · 드래그 {m.get('roi_drag2')} · 삭제 후 {m.get('roi_after_delete')} · 자동배치 {m.get('roi_preset')}")
    print(f"  버튼 라벨: OFF '{m.get('roi_off_label')}' → ON '{m.get('roi_on_label')}'")
    print(f"  근거 배지: {m.get('basis_counts')} · DOM {m.get('clip_badges_dom')}")
    print(f"  토글 OFF 재분석: 피크 {m.get('off_peaks')} 일치={m.get('off_peaks_match')} · 전부 audio={m.get('off_all_audio_basis')} · motionZ 없음={m.get('off_motion_z_none')}")
    print(f"  후보 {len(m['clips'])}개: " + ", ".join(f"{c['label']}@{c['start']}-{c['end']}" for c in m['clips']))
    print(f"  미리보기: 시작 {m['preview']['clip_start']}s → 재생위치 {m['preview']['player_time']}s, 구간끝 정지={m['preview_stops_at_end']}, 배지 '{m['preview_badge']}'")
    print(f"  구간 조정: {m['trim']}")
    print(f"  수동 추가: {m['manual_add']} / 삭제 후 {m['after_manual_delete']}개")
    print(f"  선택 해제 {m['selnone_included']} → 전체 선택 {m['selall_included']}")
    print(f"  합치기: 계획 {m['export_planned_sec']}초 → 결과 {m['result']}")
    print(f"  콘솔 에러: {errs if errs else '0건'}")
    if fails:
        print(f"  실패 항목: {fails}")

for f in ('out-desktop.mp4', 'out-mobile.mp4'):
    p = os.path.join(os.environ.get('FHC_TEST', '/tmp/futsal-test'), f)
    if os.path.exists(p):
        print(f"\nffprobe {f} ({os.path.getsize(p)} bytes)")
        print(subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                              'format=duration,format_name:stream=codec_type,codec_name,width,height',
                              '-of', 'default=nw=1', p], capture_output=True, text=True).stdout.strip())

print('\nRESULT:', 'ALL PASS' if ok_all else 'FAILED')
sys.exit(0 if ok_all else 1)
