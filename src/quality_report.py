"""Summarize measured quality separately from successful file creation."""
import html
import json
from collections import Counter
from pathlib import Path
from src.exporter import write_json_atomic


def write_summary(folder, signature, layout, *, review_enabled, manual_applied=0, manual_stale=0):
    folder = Path(folder)
    from src.source_review import recover_review_update
    recover_review_update(folder)
    source_path = folder / 'source_review.json'
    source = json.loads(source_path.read_text(encoding='utf-8')) if source_path.exists() else {}
    current = review_enabled and source.get('signature') == signature
    progress_path = folder / 'source_review_progress.json'
    progress = json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.exists() else {}
    if not review_enabled or progress.get('signature') != signature:
        progress = {}
    issues = source.get('issues', []) if current else []
    warnings = layout.get('warnings', [])
    pending = layout.get('issues', [])
    from src.translation_review import load_decisions, decision_status, source_note_issues
    decisions, decision_warning = load_decisions(folder)
    user_counts = Counter()
    user_rows = []
    regions_path = folder / 'regions.json'
    if regions_path.exists():
        snapshot = json.loads(regions_path.read_text(encoding='utf-8'))
        if snapshot.get('signature') == signature:
            rows = snapshot.get('regions', [])
            findings = [*issues, *pending, *source_note_issues(folder, rows)]
            edits_path = folder / 'translation_edits.json'
            edits = json.loads(edits_path.read_text(encoding='utf-8')).get('edits', {}) if edits_path.exists() else {}
            for row in rows:
                edit = edits.get(row['id'], {})
                if edit.get('signature') == signature and edit.get('source') == row['source']:
                    row = {**row, 'translated': edit['translated']}
                relevant = [i for i in findings if i.get('element_id') == row['id'] or str(i.get('element_id', '')).startswith(row['id']+'_cell_')]
                state = decision_status(decisions['decisions'], signature, row, relevant)
                user_counts[state] += 1
                if state != '미확인':user_rows.append({'id': row['id'], 'status': state})
    result = {'output_warnings': list(layout.get('output_warnings', [])), 'signature': signature, 'file_status': layout.get('status', 'unknown'),
              'user_review': {'counts': dict(user_counts), 'confirmed_regions': user_rows,
                              'warning': decision_warning, 'note': '사용자 판단은 자동 검수 판정과 별도이며 배치·잔존 검사를 면제하지 않습니다.'},
              'meaning_review': 'not_run' if not review_enabled else 'unavailable' if not current else source.get('status', 'unknown'),
              'meaning_candidates': len(issues),
              'meaning_regions': len({i.get('element_id') for i in issues}),
              'unchecked_regions': len({i.get('element_id') for i in issues if i.get('code') == 'source_review_unchecked'}),
              'layout_issues': dict(Counter(i.get('code', 'unknown') for i in pending)),
              'layout_warnings': dict(Counter(i.get('code', 'unknown') for i in warnings)),
              'terminology_warnings': layout.get('terminology', {}).get('warning_count', 0),
              'manual_edits_applied': manual_applied, 'manual_edits_stale': manual_stale,
              'review_coverage': {k: progress[k] for k in ('total', 'completed', 'partial', 'not_checked', 'pending', 'retained', 'not_required') if k in progress},
              'note': '파일 생성 성공과 번역 품질 확인은 별개입니다. 후보 수는 확정된 오역 수가 아닙니다.'}
    if progress:
        incomplete = sum(progress.get(k, 0) for k in ('partial', 'not_checked', 'pending'))
        result['unchecked_regions'] = max(result['unchecked_regions'], incomplete)
        if incomplete and result['meaning_review'] == 'checked':
            result['meaning_review'] = 'incomplete'
    write_json_atomic(folder / 'quality_summary.json', result)
    lines = ['# 번역 품질 요약', '', result['note'], '',
             f"- 파일 처리 상태: {result['file_status']}",
             f"- 원문 대조 상태: {result['meaning_review']}",
             f"- 원문 대조 진행 범위: {result['review_coverage']}",
             f"- 의미 검토 후보: {result['meaning_candidates']}건 / {result['meaning_regions']}영역",
             f"- 검수 미완료: {result['unchecked_regions']}영역",
             f"- 사용자 검토 상태 (자동 판정과 별도): {dict(user_counts)}",
             f"- 용어 확인 후보: {result['terminology_warnings']}건",
             f"- 직접 수정 적용: {manual_applied}건 / 이전 수정 재확인 필요: {manual_stale}건",
             f"- 배치 오류: {result['layout_issues']}", f"- 가독성·배치 경고: {result['layout_warnings']}"]
    lines += ['', f"- 부가 작업 경고: {len(result['output_warnings'])}건"]
    if decision_warning:lines.append('- 사용자 검토 기록 경고: ' + decision_warning)
    lines += [f'  - {warning}' for warning in result['output_warnings']]
    (folder / 'quality_summary.md').write_text('\n'.join(lines), encoding='utf-8')
    return result


def write_visual_review(source_pdf, translated_pdf, layout, folder, *, max_pages=12, cancel=lambda: None):
    """Local side-by-side previews of warning pages, bounded for large documents."""
    import fitz
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    problems = [*layout.get('issues', []), *layout.get('warnings', [])]
    with fitz.open(source_pdf) as original, fitz.open(translated_pdf) as translated:
        if len(original) != len(translated):
            raise ValueError('시각 검토 대상 PDF의 페이지 수가 다릅니다.')
        pages = sorted({i['page'] - 1 for i in problems if isinstance(i.get('page'), int)
                        and 1 <= i['page'] <= len(original)})
        if not pages and len(original):
            pages = [0]
        selected = pages[:max_pages]
        blocks = []
        for page in selected:
            cancel()
            for label, document in [('source', original), ('translated', translated)]:
                pdf_page = document[page]
                scale = min(1.5, 1000 / max(pdf_page.rect.width, pdf_page.rect.height))
                pdf_page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(str(folder/f'{label}-{page+1}.png'))
            reasons = [str(i.get('reason', i.get('code', ''))) for i in problems if i.get('page') == page+1]
            blocks.append(f'<section><h2>{page+1}페이지</h2><ul>' + ''.join('<li>'+html.escape(r)+'</li>' for r in reasons)
                          + f'</ul><div class="pair"><figure><figcaption>원본</figcaption><img src="source-{page+1}.png"></figure>'
                          + f'<figure><figcaption>번역본</figcaption><img src="translated-{page+1}.png"></figure></div></section>')
        document = ('<!doctype html><html lang="ko"><meta charset="utf-8"><title>PDF 시각 검토</title>'
                    '<style>body{font-family:sans-serif;margin:24px;background:#eee}.pair{display:flex;gap:16px}figure{margin:0;width:50%}img{width:100%;background:white}section{margin-bottom:32px}li{margin:8px}</style>'
                    f'<h1>PDF 시각 검토</h1><p>전체 {len(original)}페이지 중 {len(selected)}페이지를 표시합니다. '
                    f'경고 페이지 우선, 최대 {max_pages}페이지입니다. 이미지 비교는 사람의 확인을 돕는 자료이며 자동 합격 판정이 아닙니다.</p>'
                    + ''.join(blocks) + '</html>')
        (folder / 'index.html').write_text(document, encoding='utf-8')
        write_json_atomic(folder / 'coverage.json', {'total_pages': len(original), 'rendered_pages': [p+1 for p in selected],
                                                    'unrendered_warning_pages': [p+1 for p in pages[max_pages:]]})
    return folder / 'index.html'
