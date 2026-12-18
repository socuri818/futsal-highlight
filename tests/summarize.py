import json, subprocess, sys, os

path = sys.argv[1]
d = json.load(open(path))
ok_all = True
keys = ['upload_ok', 'step1_next_enabled', 'step1_to_step2_ok',
        'roi_on', 'roi_drag_ok', 'roi_delete_ok', 'roi_preset_ok',
        'roi_resize_ok', 'roi_restore_ok',
        'scan_ok', 'auto_step_ok', 'q1_peak_ok', 'q2_peak_ok', 'no_motion_basis',
        'off_scan_ok', 'off_peaks_match', 'off_all_audio_basis', 'off_motion_z_none', 'roi_back_on_ok',
        'card_slim_ok', 'inline_play_ok', 'inline_card_ok', 'inline_in_range',
        'inline_closed', 'inline_stops_at_end',
        'edit_open', 'edit_trim_ok', 'edit_label_ok', 'edit_closed', 'edit_parked',
        'quarter_play_ok', 'add_ok', 'edit_delete_ok', 'tab_nav_ok', 'to_step4_ok',
        'export_ok', 'result_not_empty', 'result_playable', 'download_ok',
        'export2_ok', 'result2_ok']

for name in ('desktop', 'mobile'):
    m = d[name]
    fails = [k for k in keys if not m.get(k)]
    errs = m.get('errors') or []
    if fails or errs:
        ok_all = False
    print(f"\n[{name}] {'PASS' if not fails and not errs else 'FAIL'}")
    print(f"  탭: {m.get('tabs')} · 처음 단계 {m.get('step_initial')} 패널 {m.get('panels_initial')}"
          f" · 다음버튼 비활성 {m.get('step1_next_disabled')}")
    print(f"  파일: {[f['name'] + ' ' + str(round(f['dur'],1)) + 's' for f in m['files']]}"
          f" · 탭1 배지 '{m.get('tab1_badge')}'")
    print(f"  Step1 → Step2: 단계 {m.get('after_next_step')} 패널 {m.get('after_next_panels')}"
          f" · 여유 {m['default_pre_post']} → {m['pre_post']}")
    print(f"  골대 영역: 캔버스 {m.get('roi_canvas_size')} · 놓기 {m.get('roi_placed')} · 옮기기 {m.get('roi_move')}"
          f" · 삭제 후 {m.get('roi_after_delete')} · 자동배치 {m.get('roi_preset')}")
    print(f"  박스 크기 버튼: 칩 {m.get('roi_pick')} · 선택 {m.get('roi_active_after_chip')}"
          f" · {m.get('roi_resize')} · 되돌림 {m.get('roi_restore_ok')}")
    print(f"  버튼 라벨: OFF '{m.get('roi_off_label')}' → ON '{m.get('roi_on_label')}'")
    print(f"  스캔 → 자동 이동: 단계 {m.get('auto_step_after_scan')} (탭2 '{m.get('tab2_badge')}' 탭3 '{m.get('tab3_badge')}')")
    print(f"  3단계 요약: {m.get('cand_note')}")
    print(f"  근거 배지: {m.get('basis_counts')} · DOM {m.get('clip_badges_dom')} · 문전움직임 없음={m.get('no_motion_basis')}")
    print(f"  토글 OFF 재분석: 피크 {m.get('off_peaks')} 일치={m.get('off_peaks_match')}"
          f" · 전부 audio={m.get('off_all_audio_basis')} · motionZ 없음={m.get('off_motion_z_none')}"
          f" · 다시 ON {m.get('roi_back_on_clips')}개")
    print(f"  피크 Q1 {m.get('q1_peaks_got')} (실제 {m.get('q1_peaks_want')}) /"
          f" Q2 {m.get('q2_peaks_got')} (실제 {m.get('q2_peaks_want')})")
    print(f"  후보 {len(m.get('clips', []))}개: "
          + ", ".join(f"{c['label']}@{c['start']}-{c['end']}" for c in m.get('clips', [])))
    print(f"  슬림 카드: {m.get('card_slim')}")
    print(f"  인라인 재생: 카드 {m.get('inline_card')} · {m.get('inline')} · 배지 '{m.get('inline_badge')}'")
    print(f"  편집 시트: 열림 {m.get('edit_open')} 슬롯 {m.get('edit_shell_slot')} · 제목 '{m.get('edit_title')}'")
    print(f"  구간 조정: {m.get('edit_trim')} · 길이 표시 '{m.get('edit_len_text')}'")
    print(f"  라벨: {m.get('edit_label_state')} / on {m.get('edit_label_on')}"
          f" · 카드 반영 '{m.get('card_label_after_edit')}'")
    print(f"  직접 추가: {m.get('add_result')} · 시트 닫힘 {m.get('add_sheet_closed')} · 단계 {m.get('add_step')}")
    print(f"  쿼터 카드 ▶ 시트: {m.get('quarter_play_sheet')} (쿼터 {m.get('quarter_play_q')})")
    print(f"  삭제 후 {m.get('after_manual_delete')}개 · 탭 이동 {m.get('tab_nav')}")
    print(f"  합치기: 계획 {m.get('export_planned_sec')}초 요약 {m.get('export_summary')}"
          f" → 결과 {m.get('result')}")
    print(f"  2회차 합치기: {m.get('result2')} (중간에 결과 숨김 {m.get('result_hidden_during_2nd')})")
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
