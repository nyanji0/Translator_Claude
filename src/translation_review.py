"""Source-bound manual corrections, advisory checks, and a review window."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from src.exporter import write_json_atomic
from src.residual_review import residue, approved, approve, residual_terms, retained_terms
from src.residual_review import clean_controls, duplicate_rendering, mixed_latin_hangul
from src.residual_review import pending_residual


def _read_edit_document(path):
    from src.source_review import read_edit_document
    return read_edit_document(path)


def find_review_records(source, preferred=None):
    """Find nearby snapshots by document identity, never by filename alone."""
    import hashlib
    source = Path(source).resolve()
    if not source.is_file():
        return []
    candidates = {source.parent / 'regions.json'}
    if preferred:
        candidates.add(Path(preferred) / 'regions.json')
    root = source.parent / 'outputs'
    if root.is_dir():
        candidates.update(root.rglob('regions.json'))
    with source.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    matches = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('regions'), list) or not data.get('signature'):
                continue
            recorded_hash = data.get('source_sha256')
            same_path = bool(data.get('source_file')) and Path(data['source_file']).resolve() == source
            match = recorded_hash == digest or (same_path and not recorded_hash)
            if not match:
                receipt_path = path.parent / 'translation_stage3.json'
                if receipt_path.is_file():
                    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
                    match = (receipt.get('signature') == data['signature']
                             and receipt.get('output_sha256') == digest)
            if match:
                matches.append(path.resolve())
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return sorted(set(matches), key=lambda p: str(p))


def needs_priority_review(issues, *, blocked=False, changed=False):
    if blocked or changed:
        return True
    for issue in issues:
        if issue.get('code') == 'source_note':
            return True
        if issue.get('code') == 'source_review_unchecked' or issue.get('retryable'):
            return True
        if issue.get('severity') == 'error' or is_layout_issue(issue):
            return True
        # Keep uncertain meaning findings visible; only explicit style advice is optional.
        if issue.get('code') == 'source_review' and not issue.get('reason', '').startswith('한국어 표현 확인:'):
            return True
    return False


def is_layout_issue(issue):
    return issue.get('code') in {'image_reading_required','overflow', 'vertical_overflow', 'bbox', 'source_geometry',
        'illustration_overlap', 'unsupported_layout', 'page', 'font', 'retained_overlap', 'translation_overlap', 'invisible_translation', 'partial_invisible_translation', 'text_verification', 'source_text_remaining'}


def source_note_issues(folder, regions):
    """Source-bound annotations remain outside the translated PDF body."""
    path = Path(folder) / 'source_notes.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'notes': []}
    notes = data.get('notes') if isinstance(data, dict) else None
    if not isinstance(notes, list):
        raise ValueError('원문 주석 기록 형식 오류')
    rows = {r['id']: r for r in regions}
    issues = []
    for note in notes:
        if not isinstance(note, dict) or not isinstance(note.get('note'), str):
            raise ValueError('원문 주석 항목 형식 오류')
        row = rows.get(note.get('element_id'))
        if row and row['source'] == note.get('source'):
            issues.append({'page': row['page'], 'element_id': row['id'], 'code': 'source_note',
                           'severity': 'uncertain', 'reason': '[원문 주석 · 본문 유지] ' + note['note']})
    stale_path = Path(folder) / 'stale_edits.json'
    if stale_path.exists():
        stale = json.loads(stale_path.read_text(encoding='utf-8'))
        edits_path = Path(folder) / 'translation_edits.json'
        edits = _read_edit_document(edits_path).get('edits', {}) if edits_path.exists() else {}
        for item in stale.get('items', []):
            for match in item.get('related_regions', []):
                row = rows.get(match['id'])
                if not row or row['source'] != match['source']:
                    continue
                current = edits.get(row['id'], {})
                if current.get('signature') == stale.get('signature') and current.get('source') == row['source']:
                    continue  # User has already saved a decision for the new region.
                issues.append({'page': row['page'], 'element_id': row['id'], 'code': 'source_note',
                    'severity':'uncertain', 'reason':'[이전 사용자 수정 복구 확인] 영역 구성이 변경되어 자동 적용하지 않았습니다.\n'
                    + '이전 원문: ' + str(item.get('previous_source','')) + '\n이전 수정: ' + str(item.get('translated',''))})
    return issues


def rebind_source(path, snapshot, replacement):
    """Only rebind a missing original to byte-identical content; preserve review signature."""
    import hashlib
    replacement = Path(replacement)
    expected = snapshot.get('source_sha256')
    if not expected or not replacement.is_file():
        raise ValueError('원본 확인 정보 또는 선택한 파일이 없습니다.')
    with replacement.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError('기존 원본과 내용이 다릅니다. 기존 번역 기록에 연결할 수 없습니다.')
    path = Path(path)
    if json.loads(path.read_text(encoding='utf-8')) != snapshot:
        raise ValueError('작업 기록이 변경되었습니다. 다시 열어 주세요.')
    updated = {**snapshot, 'source_file': str(replacement.resolve())}
    write_json_atomic(path, updated)
    return updated


def apply_edits(folder, signature, elements, translations):
    path = Path(folder) / 'translation_edits.json'
    result = {key: clean_controls(value) for key, value in translations.items()}
    for key, text in result.items():
        if translations[key].strip() and not text.strip():
            raise ValueError('제어문자를 제거한 번역문이 비어 있습니다: ' + key)
    for el in elements:
        if el.metadata.get('image_pending') or el.metadata.get('image_overlay'):
            el.metadata['image_review_state']='pending'
        el.metadata.pop('translation_layout_parts', None)
        el.metadata.pop('preserve_line_breaks', None)
    if not path.exists():
        return result, 0, 0
    from src.source_review import read_edit_document
    data = read_edit_document(path)
    by_id = {e.element_id: e for e in elements}
    applied = stale = 0
    stale_records = []
    recovered_records = []
    def member_matches(old_key, element):
        members = element.metadata.get('member_ids', [])
        base = old_key.rsplit('_paragraph_', 1)[0]
        return (old_key in members or base in members or
                base == element.element_id.rsplit('_paragraph_', 1)[0] or
                any(member.startswith(base + '_piece_') for member in members))
    for key, edit in data.get('edits', {}).items():
        el = by_id.get(key)
        related = [e for e in elements if member_matches(key,e)]
        recovered = False
        if el is None and edit.get('signature') == signature:
            exact = [e for e in related if e.source_content == edit.get('source') and
                     e.element_id not in data.get('edits', {}) and sum(
                         1 for old_key, old in data.get('edits', {}).items()
                         if member_matches(old_key,e) and
                         old.get('source') == e.source_content and old.get('signature') == signature) == 1]
            if len(exact) == 1:
                el = exact[0]
                recovered = True
        if (edit.get('signature') != signature or el is None or
                edit.get('source') != el.source_content):
            stale += 1
            stale_records.append({'id': key, 'previous_source': edit.get('source'),
                                  'current_source': el.source_content if el else None,
                                  'translated': edit.get('translated'),
                                  'related_regions': [{'id': e.element_id, 'source': e.source_content}
                                                      for e in related],
                                  'reason': '영역 없음' if el is None else '원문 변경' if edit.get('source') != el.source_content else '작업 설정 변경'})
            continue
        text = edit.get('translated')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('저장된 직접 수정 번역문이 비어 있습니다: ' + key)
        text = clean_controls(text)
        if not text.strip():
            raise ValueError('제어문자를 제거한 직접 수정 번역문이 비어 있습니다: ' + key)
        result[el.element_id] = text.strip()
        if (el.metadata.get('image_pending') or el.metadata.get('image_overlay')) and text.strip()!=el.source_content:
            state=('keep_original' if text.strip()=='[원본 이미지 유지]' else 'manual_text')
            # Older snapshots may contain the same placeholder twice. Apply only
            # a signature/source-validated decision to geometrically identical copies.
            for duplicate in elements:
                if (duplicate.element_id == el.element_id and duplicate.source_content == el.source_content
                        and duplicate.bbox == el.bbox and (duplicate.metadata.get('image_pending') or duplicate.metadata.get('image_overlay'))):
                    duplicate.metadata['image_review_state']=state
        if recovered:
            recovered_records.append({'previous_id':key, 'element_id':el.element_id,
                                      'source':el.source_content, 'translated':text.strip()})
        el.metadata['preserve_line_breaks'] = True
        if not recovered and edit.get('layout_text') == text.strip():
            el.metadata['translation_layout_parts'] = edit.get('layout_parts')
        applied += 1
    write_json_atomic(Path(folder) / 'stale_edits.json', {'signature': signature, 'items': stale_records,
                      'recovered': recovered_records,
                      'note': '자동 적용하지 않은 이전 수정입니다. 원문을 확인한 뒤 검토창에서 다시 반영하세요.'})
    return result, applied, stale


def save_edit(path, snapshot, region, text, *, purpose=None):
    if purpose not in (None, 'translation', 'intentional_numbers'):
        raise ValueError('지원하지 않는 수정 목적입니다.')
    text = clean_controls(text)
    path = Path(path)
    current = json.loads(path.read_text(encoding='utf-8'))
    if current != snapshot:
        raise ValueError('번역 결과가 다른 작업에서 변경됐습니다. 검토 창을 다시 열어 주세요.')
    if not text.strip():
        raise ValueError('빈 번역문은 저장할 수 없습니다.')
    edits_path = path.parent / 'translation_edits.json'
    from src.source_review import read_edit_document
    data = read_edit_document(edits_path)
    previous = data['edits'].get(region['id'], {})
    # Keep the prior value even when reverting to the generated text removes the active edit.
    if (previous.get('translated', region['translated']) != text.strip()
            or previous and purpose is not None and previous.get('purpose', 'translation') != purpose):
        history = data.setdefault('history', [])
        history.append({'id': region['id'], 'saved_at': datetime.now(timezone.utc).isoformat(),
                        'previous': previous.copy(), 'replacement': text.strip(),
                        'before': previous.get('translated', region['translated']),
                        'source': region['source'], 'signature': snapshot['signature'],
                        'actor': 'user', 'purpose': purpose or previous.get('purpose', 'translation')})
    base = (previous.get('base_translation', region['translated'])
            if previous.get('signature') == snapshot['signature'] and previous.get('source') == region['source']
            else region['translated'])
    data['edits'][region['id']] = {'signature': snapshot['signature'],
        'source': region['source'], 'translated': text.strip(), 'base_translation': base,
        'protected': True, 'purpose': purpose or previous.get('purpose', 'translation'),
        'updated_at': datetime.now(timezone.utc).isoformat()}
    if previous.get('layout_text') == text.strip():
        data['edits'][region['id']].update({k: previous[k] for k in ('layout_parts', 'layout_text') if k in previous})
    if (text.strip() == base and not previous and purpose != 'intentional_numbers'
            and not data['edits'][region['id']].get('layout_parts')):
        data['edits'].pop(region['id'], None)
    write_json_atomic(edits_path, data)


def review_category(region, issues=(), *, changed=False):
    relevant = [i for i in issues if i.get('element_id') == region['id']]
    if any(i.get('code') == 'source_review_unchecked' for i in relevant):
        return '검수 미완료'
    if changed:
        return '사용자 수정'
    if any(i.get('severity') != 'style' for i in relevant) or quality_reasons(region):
        return '판단 필요'
    if region.get('draft_translated', region['translated']) != region.get('reviewed_translated', region['translated']):
        return '자동 수정'
    return '기타'


def change_spans(before, after):
    """Character offsets for UI highlighting; never alter either text."""
    from difflib import SequenceMatcher
    return [(tag, a, b, c, d) for tag, a, b, c, d in
            SequenceMatcher(None, before, after, autojunk=False).get_opcodes() if tag != 'equal']


REVIEW_DECISIONS = ('미확인', '수정 완료', '현재 번역 유지', '원문 불일치 확인', '보류')


def load_decisions(folder, *, recover=False):
    """Never treat malformed records as approval; preserve the original on recovery."""
    path = Path(folder) / 'user_review_decisions.json'
    empty = {'decisions': {}, 'history': []}
    if not path.exists():return empty, ''
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('decisions'), dict) or not isinstance(data.get('history', []), list):
            raise ValueError('검토 기록 구조 오류')
        for key, record in data['decisions'].items():
            if (not isinstance(record, dict) or record.get('status') not in REVIEW_DECISIONS
                    or any(not isinstance(record.get(k), str) for k in ('signature', 'source', 'translated'))
                    or not isinstance(record.get('issues'), list)):
                raise ValueError('검토 판단 항목 구조 오류')
        return data, ''
    except (ValueError, UnicodeError) as exc:
        message = '검토 판단 기록을 읽을 수 없어 미확인으로 표시합니다: ' + str(exc)
        if recover:
            # Exclusive creation prevents overwriting any earlier recovery copy.
            backup = path.with_name(path.name + '.' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.bak')
            with backup.open('xb') as stream:stream.write(path.read_bytes())
            message += ' · 원본 보존: ' + backup.name
        return empty, message


def decision_status(records, signature, region, issues=()):
    if not isinstance(records, dict):return '미확인'
    record = records.get(region['id'], {})
    if not isinstance(record, dict):return '미확인'
    if (record.get('signature') != signature or record.get('source') != region['source']
            or record.get('translated') != region['translated'].strip()
            or record.get('issues') != decision_evidence(issues)):
        return '미확인'
    return record.get('status') if record.get('status') in REVIEW_DECISIONS else '미확인'


def decision_evidence(issues):
    return sorted({json.dumps(i, ensure_ascii=False, sort_keys=True) for i in issues})


def save_decision(path, snapshot, region, text, status, issues=()):
    if status not in REVIEW_DECISIONS:
        raise ValueError('지원하지 않는 검토 상태입니다.')
    path = Path(path)
    if json.loads(path.read_text(encoding='utf-8')) != snapshot:
        raise ValueError('번역 결과가 변경됐습니다. 검토 창을 다시 열어 주세요.')
    target = path.parent / 'user_review_decisions.json'
    data, _ = load_decisions(path.parent, recover=True)
    record = {'signature': snapshot['signature'], 'source': region['source'],
              'translated': text.strip(), 'status': status, 'issues': decision_evidence(issues),
              'updated_at': datetime.now(timezone.utc).isoformat()}
    data.setdefault('history', []).append({'id': region['id'], 'previous': data['decisions'].get(region['id']), 'current': record})
    data['decisions'][region['id']] = record
    write_json_atomic(target, data)
    return data['decisions']


def confirm_unchecked(path, snapshot, rows, issues_by_id):
    """Atomically confirm only the supplied unchecked rows; keep all other decisions."""
    path = Path(path)
    if json.loads(path.read_text(encoding='utf-8')) != snapshot:
        raise ValueError('번역 결과가 변경됐습니다. 검토 창을 다시 열어 주세요.')
    data, _ = load_decisions(path.parent, recover=True)
    count = 0
    for row in rows:
        issues = issues_by_id.get(row['id'], [])
        if decision_status(data['decisions'], snapshot['signature'], row, issues) != '미확인':
            continue
        if not row['translated'].strip():
            raise ValueError('빈 번역문은 확인 처리할 수 없습니다.')
        record = {'signature': snapshot['signature'], 'source': row['source'],
                  'translated': row['translated'].strip(), 'status': '현재 번역 유지',
                  'issues': decision_evidence(issues),
                  'updated_at': datetime.now(timezone.utc).isoformat()}
        data.setdefault('history', []).append({'id': row['id'],
            'previous': data['decisions'].get(row['id']), 'current': record, 'action': 'bulk_confirm'})
        data['decisions'][row['id']] = record
        count += 1
    if count:
        write_json_atomic(path.parent / 'user_review_decisions.json', data)
    return data['decisions'], count


def matches_review_search(region, text, query, name_entry=None):
    if name_entry is not None:
        from src.glossary.prompts import contains_term
        return any(contains_term(region['source'], term)
                   for term in [name_entry['source'], *name_entry.get('aliases', [])])
    return query.strip().casefold() in (region['source'] + ' ' + text).casefold()


def replacement_preview(regions, edited, find, replacement):
    if not find:
        raise ValueError('찾을 표현을 입력해 주세요.')
    if find == replacement:
        raise ValueError('찾을 표현과 바꿀 표현이 같습니다.')
    result = []
    for key, region in regions.items():
        before = edited.get(key, region['translated'])
        count = before.count(find)
        if count:
            after = before.replace(find, replacement)
            if not clean_controls(after).strip():
                raise ValueError('치환 후 빈 번역문이 되는 영역이 있습니다.')
            result.append({'id': key, 'before': before, 'after': after, 'count': count})
    return result


def saved_edits_preview(filename, regions, edited):
    """Explicit import may cross job signatures, but never source or region boundaries."""
    document = json.loads(Path(filename).read_text(encoding='utf-8-sig'))
    if not isinstance(document, dict) or not isinstance(document.get('edits'), dict):
        raise ValueError('translation_edits.json 수정 기록 파일을 선택해 주세요.')
    changes, skipped = [], 0
    for key, entry in document['edits'].items():
        if (not isinstance(entry, dict) or not isinstance(entry.get('source'), str)
                or not isinstance(entry.get('translated'), str)):
            raise ValueError('저장된 수정 항목의 형식이 올바르지 않습니다.')
        text = clean_controls(entry['translated']).strip()
        if not text:
            raise ValueError('저장된 수정에 빈 번역문이 있습니다.')
        row = regions.get(key)
        if row is None or row['source'] != entry['source']:
            skipped += 1
            continue
        before = edited.get(key, row['translated'])
        if before.strip() == text:
            continue
        changes.append({'id': key, 'before': before, 'after': text,
                        'purpose': entry.get('purpose') if entry.get('purpose') in
                        ('translation', 'intentional_numbers') else 'translation'})
    return changes, skipped


def quality_reasons(region):
    if region.get('image_pending') and region.get('image_review_state','pending')=='pending':
        return ['이미지 판독 미확정: 이미지 원문 확인 후 번역어를 수정 저장하거나 원본 유지를 선택하세요.']
    if region.get('image_location_required') and region.get('translated','').strip()!='[원본 이미지 유지]':
        return ['큰 이미지 글자 위치 확인 필요 · 원문을 유지하려면 [원본 이미지 유지] 입력']
    if region.get('image_pending') and region.get('source')==region.get('translated'):
        return ['이미지 판독 미확정: 이미지 원문 보기 후 번역어를 입력하세요.']
    if region.get('language_preserved'):return []
    if region.get('target_language','ko')!='ko':return [] if region.get('translated','').strip() else ['빈 번역문']
    text = region.get('translated', '')
    reasons = []
    if clean_controls(text) != text:
        reasons.append('인쇄할 수 없는 제어문자: 저장·출력 시 제거')
    if duplicate_rendering(region.get('source', ''), text):
        reasons.append('중복 번역·괄호 병기 후보: 원문과 대조 필요')
    if not text.strip():
        reasons.append('빈 번역문')
    if residue(text):
        reasons.append('일본어·한자 잔존 후보')
    source = region.get('source', '')
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    source_lines = [line.strip() for line in source.splitlines() if line.strip()]
    if (any(len(a) >= 4 and a == b for a, b in zip(lines, lines[1:]))
            and not any(a == b for a, b in zip(source_lines, source_lines[1:]))):
        reasons.append('번역문에 연속 중복 문장·제목: 원문과 대조 필요')
    if len(source.strip()) < 80 and len(text.strip()) > max(80, len(source.strip()) * 4):
        reasons.append('짧은 원문에 비해 번역문이 크게 늘어남: 설명 추가 여부 확인')
    if mixed_latin_hangul(text):
        reasons.append('한글·영문 혼합 표기')
    if text == region.get('source') and re.search(r'[A-Za-zぁ-ヺ一-龥]', text):
        reasons.append('원문 유지: 약어인지 확인')
    return reasons


def reconcile_saved_output(path, data):
    """Clear stale UI failure only with a newer, content-bound export receipt."""
    import hashlib
    path = Path(path)
    receipt_path = path.parent / 'translation_stage3.json'
    if not data.get('export_failure'):
        return data
    try:
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        if (receipt.get('status') != 'exported' or receipt.get('signature') != data.get('signature')
                or receipt_path.stat().st_mtime_ns < path.stat().st_mtime_ns):
            return data
        texts = {row['id']: row['translated'] for row in data['regions']}
        saved = receipt.get('translations', {})
        if any(saved.get(key) != text for key, text in texts.items()):
            return data
        edits_path = path.parent / 'translation_edits.json'
        if edits_path.exists():
            from src.source_review import read_review_edits
            for key, edit in read_review_edits(edits_path).items():
                if edit.get('signature') == data['signature'] and key in texts and edit.get('translated') != texts[key]:
                    return data
        output = Path(receipt['output'])
        if not output.is_absolute():
            output = output.resolve()
        if not receipt.get('output_sha256'):
            return data
        with output.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != receipt['output_sha256']:
                return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return data  # Missing/invalid proof never hides a real failure.
    recovered = {**data, 'export_failure': None}
    try:
        write_json_atomic(path, recovered)
    except OSError:
        # This window can still show verified state while the file is locked.
        pass
    return recovered


class TranslationReviewWindow:
    def __new__(cls, parent, path, on_regenerate=None, on_action=None, issues=None):
        # Delayed UI imports keep persistence usable from CLI/tests.
        import customtkinter as ctk
        from tkinter import ttk, messagebox, PanedWindow
        from src.error_dialog import show_error
        from src.file_dialogs import ask_open_file
        window = ctk.CTkToplevel(parent)
        window.title('3차 · 사용자 최종 검토 · 원문과 대조')
        window.geometry('1100x800')
        window.minsize(900,700)
        path = Path(path)
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data.get('regions'), list) or not data.get('signature'):
            window.destroy()
            raise ValueError('regions.json 번역 영역 기록을 선택해 주세요.')
        data = reconcile_saved_output(path, data)
        export_failure = data.get('export_failure') or {}
        issues = list(issues or [])
        issues.extend(i for i in source_note_issues(path.parent, data['regions']) if i not in issues)
        if not export_failure.get('retry_allowed'):
            for issue in export_failure.get('issues', []):
                if issue not in issues:issues.append(issue)
        is_xlsx = data.get('output_format') == 'xlsx'
        output_label = {'xlsx': '엑셀', 'docx': 'DOCX', 'markdown': 'Markdown'}.get(data.get('output_format'), 'PDF')
        def location(r):
            return f"{r.get('sheet')}!{r.get('cell')}" if r.get('cell') else str(r['page']) + '페이지'
        # UI state is derived; never mutate the snapshot used by save conflict checks.
        regions = {r['id']: dict(r) for r in data['regions']}
        repairs_path = path.parent / 'residual_repairs.json'
        repairs = json.loads(repairs_path.read_text(encoding='utf-8')) if repairs_path.exists() else {}
        warnings_path = path.parent / 'terminology_review.json'
        warnings = json.loads(warnings_path.read_text(encoding='utf-8')).get('warnings', []) if warnings_path.exists() else []
        term_ids = {w['element_id'] for w in warnings}
        layout_ids = set()
        issues_by_id = {}
        layout_reasons = {}
        for issue in issues or []:
            key = issue.get('element_id', '')
            # Exporter may split a region into cells while retaining its parent ID.
            if key not in regions and '_cell_' in key:
                key = key.rsplit('_cell_', 1)[0]
            layout_reasons.setdefault(key, []).append(issue['reason'])
            issues_by_id.setdefault(key, []).append(issue)
            if is_layout_issue(issue):layout_ids.add(key)
        # Keep passed historical failures discoverable without treating them as blockers.
        historical_layout_ids = set()
        for issue in export_failure.get('issues', []):
            key = issue.get('element_id', '')
            if key not in regions and '_cell_' in key:
                key = key.rsplit('_cell_', 1)[0]
            if is_layout_issue(issue):historical_layout_ids.add(key)
        decision_path = path.parent / 'user_review_decisions.json'
        decision_data, decision_warning = load_decisions(path.parent)
        decisions = decision_data['decisions']
        if decision_warning:
            ctk.CTkLabel(window, text=decision_warning, text_color='#e99b45', wraplength=1000).pack(fill='x', padx=12)
        edited = {}
        saved_image_text = {key:r['translated'].strip() for key,r in regions.items()
                            if (r.get('image_pending') or r.get('image_overlay')) and r.get('image_review_state') in ('manual_text','keep_original')}
        edits_path = path.parent / 'translation_edits.json'
        if edits_path.exists():
            for key, edit in _read_edit_document(edits_path).get('edits', {}).items():
                if edit.get('signature') == data['signature'] and key in regions and edit['source'] == regions[key]['source']:
                    edited[key] = edit['translated']
                    if regions[key].get('image_pending') or regions[key].get('image_overlay'):saved_image_text[key]=edit['translated'].strip()
        from src.glossary.loader import GlossaryLoader, combine_glossaries
        from src.glossary.prompts import GlossaryPromptBuilder
        from src.models import ParsedElement, ElementType
        builder = GlossaryPromptBuilder()
        def load_terms(key):
            value = data.get(key)
            return GlossaryLoader().load(value) if value and Path(value).is_file() else {}
        glossary, _ = combine_glossaries(load_terms('rulebook_path'), load_terms('glossary_path'))
        term_cache = {}
        def term_warnings(r, text):
            cache_key = (r['id'], text)
            if cache_key in term_cache:return term_cache[cache_key]
            element = ParsedElement(text, ElementType.TEXT, source_content=r['source'],
                element_id=r['id'], page_num=r['page']-1, translation_status='translated')
            result = builder.check(glossary, [element])
            term_cache[cache_key] = result
            return result
        controls = ctk.CTkFrame(window)
        controls.pack(fill='x', padx=12, pady=8)
        query = ctk.CTkEntry(controls, placeholder_text='원문·번역문 검색')
        query.pack(side='left', fill='x', expand=True, padx=8)
        only = ctk.CTkCheckBox(controls, text='검토 후보만')
        if on_action and data.get('workflow_stage') != 3:
            only.select()
        only.pack(side='left', padx=8)
        category = ctk.CTkOptionMenu(controls, values=['미해결 중요 오류', '참고 안내', '우선 검토', '생성 차단', '검토 완료', '보류', '원문 주석', '전체', '잔존 확인', '배치 영역 확인', '판단 필요', '검수 미완료', '사용자 수정', '자동 수정', '기타'],
                                     command=lambda _: refresh())
        category.pack(side='left', padx=4)
        category.set('미해결 중요 오류')
        summary = ctk.CTkLabel(window, text='')
        summary.pack(fill='x', padx=12)
        footer = ctk.CTkFrame(window)
        footer.pack(side='bottom', fill='x', padx=12, pady=4)
        result_count = ctk.CTkLabel(footer, text='')
        result_count.pack(anchor='w', padx=8)
        tree = ttk.Treeview(window, columns=('page', 'source', 'reason'), show='headings', height=10)
        for name, label in [('page','시트·셀' if is_xlsx else '페이지'),('source','원문'),('reason','확인 사항')]:
            tree.heading(name, text=label)
        tree.column('page', width=180 if is_xlsx else 60, stretch=False)
        tree.pack(fill='both', expand=True, padx=12)
        fields = PanedWindow(window, orient='horizontal', sashwidth=8,
                             sashrelief='raised', background='#cccccc', height=380)
        fields.pack(fill='both', expand=True, padx=12, pady=8)
        left, right = ctk.CTkFrame(fields), ctk.CTkFrame(fields)
        fields.add(left, minsize=240, stretch='always')
        fields.add(right, minsize=240, stretch='always')
        for panel in (left, right):
            panel.grid_columnconfigure(0, weight=1)
            panel.grid_rowconfigure(1, weight=1, minsize=100)
        ctk.CTkLabel(left,text='원문').grid(row=0,column=0)
        ctk.CTkLabel(right,text='번역문 · 직접 수정 가능').grid(row=0,column=0)
        source_box, target_box = ctk.CTkTextbox(left), ctk.CTkTextbox(right)
        source_box.grid(row=1,column=0,sticky='nsew',padx=4)
        target_box.grid(row=1,column=0,sticky='nsew',padx=4)
        ctk.CTkLabel(left,text='번역 로그 · 이전/다음 원문').grid(row=3,column=0)
        ctk.CTkLabel(right,text='오류 · 경고 · 이전 배치 기록').grid(row=3,column=0)
        context_box = ctk.CTkTextbox(left, height=130, wrap='word', activate_scrollbars=True)
        context_box.grid(row=4,column=0,sticky='ew',padx=4)
        warning_box = ctk.CTkTextbox(right, height=130, wrap='word', activate_scrollbars=True)
        warning_box.grid(row=4,column=0,sticky='ew',padx=4)
        window.after_idle(lambda: fields.sash_place(0, fields.winfo_width() // 2, 0))
        def show_warnings(key=None):
            messages = []
            failure_items = export_failure.get('issues', [])
            if failure_items:
                current_texts = {k: edited.get(k, r['translated']).strip() for k, r in regions.items()}
                checked = export_failure.get('checked_translations')
                valid_check = export_failure.get('retry_allowed') and (checked is None or checked == current_texts)
                status = ('재검사 통과 · 아래는 이전 실패 기록입니다.' if valid_check
                          else '이전 실패 기록 · 수정 후 저장 후 배치 검사를 실행하세요.')
                messages.append(status)
            for issue in issues + [i for i in failure_items if i not in issues]:
                issue_key = issue.get('element_id', '')
                parent_key = issue_key.rsplit('_cell_', 1)[0]
                if key and key not in (issue_key, parent_key):continue
                reason = issue.get('reason', '')
                if key and edited.get(key, regions[key]['translated']) != export_failure.get('translations', {}).get(key, regions[key]['translated']) and is_layout_issue(issue):
                    reason = '수정 전 검사 기록 · 재검사 필요: ' + reason
                messages.append(f"{issue.get('page', '-')}페이지 {issue_key}: {reason}")
            if key:
                messages.extend(w['reason'] for w in term_warnings(regions[key], edited.get(key, regions[key]['translated'])))
            warning_box.configure(state='normal');warning_box.delete('1.0','end')
            warning_box.insert('1.0', '\n\n'.join(messages) or '표시할 오류·경고가 없습니다.')
            warning_box.configure(state='disabled');warning_box.yview_moveto(0)
        verdict_file = path.parent / 'source_review_verdicts.json'
        verdict_records = {}
        if verdict_file.exists():
            try:
                verdict_data = json.loads(verdict_file.read_text(encoding='utf-8'))
                if verdict_data.get('signature') == data['signature']:
                    verdict_records = verdict_data.get('regions', {})
            except (OSError, ValueError):
                pass  # Auxiliary status must not prevent opening saved translations.
        ordered = list(regions)
        selected = [None]
        purposes = {}
        def suggest_context():
            import queue
            import threading
            from src.context_suggestion import review_context, propose
            from src.translator import OllamaTranslator
            if not selected[0]:
                return
            key = selected[0]
            before = target_box.get('1.0', 'end-1c')
            focus = ''
            for box in (target_box, source_box):
                try:
                    focus = box.get('sel.first', 'sel.last')
                    if focus: break
                except Exception:
                    pass
            combo = getattr(parent, 'review_model_combo', None)
            model = combo.get() if combo else data.get('review_model')
            if not model:
                show_error('수정 제안', '메인 화면에서 검수·자동 수정 모델을 선택해 주세요.', parent=window)
                return
            context = review_context(regions, key)
            dialog = ctk.CTkToplevel(window)
            dialog.title('문맥으로 수정 제안 · 적용 전 비교')
            dialog.geometry('850x650')
            ctk.CTkLabel(dialog, text=f'검수 모델: {model} · 선택 영역만 수정합니다.').pack()
            focus_entry = ctk.CTkEntry(dialog, placeholder_text='수정할 단어·요청 (비워 두면 영역 전체 점검)')
            focus_entry.pack(fill='x', padx=10, pady=6); focus_entry.insert(0, focus)
            preview = ctk.CTkTextbox(dialog, wrap='word')
            preview.pack(fill='both', expand=True, padx=10)
            preview.insert('1.0', '대상 원문:\n' + regions[key]['source'] + '\n\n현재 번역:\n' + before +
                '\n\n참고 문맥:\n' + json.dumps(context, ensure_ascii=False, indent=2))
            preview.configure(state='disabled')
            status = ctk.CTkLabel(dialog, text='요청을 확인한 뒤 제안 생성을 누르세요.')
            status.pack()
            result = [None]
            cancelled = threading.Event()
            dialog.bind('<Destroy>', lambda event: cancelled.set() if event.widget is dialog else None, add='+')
            def close():
                cancelled.set(); dialog.destroy()
            dialog.protocol('WM_DELETE_WINDOW', close)
            def apply_proposal():
                if selected[0] != key or target_box.get('1.0','end-1c') != before:
                    show_error('수정 제안', '선택 영역 또는 번역문이 변경되었습니다. 새로 제안해 주세요.', parent=dialog)
                    return
                after = result[0]['translated']
                if not result[0]['valid'] and not messagebox.askyesno('추가 확인 필요',
                        '수치·용어·잔존 등의 자동 검증을 통과하지 못했습니다. 직접 확인한 수정안으로 적용할까요?', parent=dialog):
                    return
                # Use the existing manual-edit save/history/revalidation path.
                target_box.delete('1.0','end'); target_box.insert('1.0',after)
                stash()
                close()
            apply_button = ctk.CTkButton(dialog, text='선택 영역에 적용 · 저장은 별도', state='disabled', command=apply_proposal)
            apply_button.pack(pady=6)
            def generate():
                request = focus_entry.get()
                start.configure(state='disabled'); apply_button.configure(state='disabled')
                status.configure(text='문맥을 참고하여 로컬 모델이 수정안을 생성 중입니다…')
                messages = queue.Queue()
                translator = OllamaTranslator(model=model, output_format='json', think=False,
                    options={'temperature':0, 'num_ctx':8192, 'num_predict':4096}, max_seconds=180)
                def check_cancel():
                    if cancelled.is_set(): raise RuntimeError('수정 제안 취소')
                translator.cancel_check = check_cancel
                def worker():
                    try: messages.put((True, propose(translator, regions[key], before, request, context, glossary)))
                    except Exception as exc: messages.put((False, str(exc)))
                def poll():
                    if not dialog.winfo_exists(): cancelled.set(); return
                    try: ok, value = messages.get_nowait()
                    except queue.Empty: dialog.after(100, poll); return
                    start.configure(state='normal')
                    if not ok:
                        status.configure(text='제안 실패 · 기존 번역은 유지됩니다.')
                        show_error('수정 제안', value, parent=dialog); return
                    result[0] = value
                    preview.configure(state='normal'); preview.delete('1.0','end')
                    preview.insert('1.0', '원문:\n'+regions[key]['source']+'\n\n현재 번역:\n'+before+
                        '\n\n수정안:\n'+value['translated']+'\n\n변경 이유:\n'+value['reason']+
                        '\n\n검사 안내:\n'+('\n'.join(value.get('warnings', [])) or '구조 검사에서 발견된 문제 없음 · 의미 확인 필요')+
                        '\n\n변경 비교 (- 이전 / + 수정):\n'+value['difference']+
                        '\n\n참고 문맥:\n'+json.dumps(context, ensure_ascii=False, indent=2))
                    preview.configure(state='disabled')
                    status.configure(text='형식·수치·용어 검사 통과 · 의미 정확성은 별도 확인하세요.' if value['valid'] else
                        '자동 검사 미통과 · 수치·용어·누락 등을 직접 확인하세요.')
                    apply_button.configure(state='normal')
                threading.Thread(target=worker, daemon=True).start()
                dialog.after(100, poll)
            start = ctk.CTkButton(dialog, text='제안 생성', command=generate)
            start.pack(pady=6)
        ctk.CTkButton(right, text='문맥으로 수정 제안', command=suggest_context).grid(row=2,column=0,sticky='w')
        def show_image_source():
            ids=tree.selection()
            if not ids:return
            row=regions[ids[0]]
            if not row.get('image_overlay') or not row.get('bbox'):
                messagebox.showinfo('이미지 원문','이미지 글자 항목을 선택하세요.',parent=window);return
            import fitz,base64,tkinter as tk
            with fitz.open(data['source_file']) as pdf:
                page=pdf[row['page']-1];page.set_rotation(0)
                rect=fitz.Rect(row['bbox']);scale=min(4,900/max(1,rect.width))
                png=page.get_pixmap(matrix=fitz.Matrix(scale,scale),clip=rect,alpha=False).tobytes('png')
            dialog=tk.Toplevel(window);dialog.title('이미지 원문 · 번역문 칸에서 직접 수정')
            photo=tk.PhotoImage(data=base64.b64encode(png))
            label=tk.Label(dialog,image=photo);label.image=photo;label.pack(padx=10,pady=10)
            tk.Label(dialog,text='원래 검토 창의 번역문 칸에 번역어를 입력하고 수정 저장하세요.').pack(padx=10,pady=10)
        ctk.CTkButton(right,text='이미지 원문 보기',command=show_image_source).grid(row=2,column=1,sticky='e')
        target_box.grid_configure(columnspan=2)
        def stash():
            if selected[0]:
                edited[selected[0]] = target_box.get('1.0','end-1c')
                purposes.setdefault(selected[0], 'translation')
        def select(_event=None):
            ids=tree.selection()
            if not ids:return
            stash()
            selected[0]=ids[0]
            r=regions[ids[0]]
            decision_choice.set(decision_status(decisions, data['signature'], {**r, 'translated': edited.get(r['id'],r['translated'])}, issues_by_id.get(r['id'], [])))
            stored = _read_edit_document(edits_path).get('edits', {}).get(r['id'], {}) if edits_path.exists() else {}
            purposes.setdefault(r['id'], stored.get('purpose', 'translation'))
            index = ordered.index(ids[0])
            context = []
            verdict = verdict_records.get(r['id'], {})
            if (verdict.get('status') == 'screened_out' and verdict.get('source') == r['source']
                    and verdict.get('translated') == edited.get(r['id'], r['translated'])):
                context.append('2차: 자동 검사상 후보 아님 · 모델 검수 미실시')
            if 'draft_translated' in r:
                context.append('1차 · 초벌 번역 (보존본):\n' + r['draft_translated'])
                context.append('2차 · 검토 후 번역:\n' + r.get('reviewed_translated', r['translated']))
                context.append('2차 변경 사유: ' + (' / '.join(r.get('review_changes', [])) or '자동 수정 없음'))
            for repair in repairs.values():
                if (repair.get('id') == r['id'] and repair.get('source') == r['source']
                        and repair.get('translated') == r['translated'] and repair.get('before') != r['translated']):
                    context.append('자동 보정 전 번역:\n' + repair['before'])
                    break
            for label, neighbor in [('前', index - 1), ('後', index + 1)]:
                if 0 <= neighbor < len(ordered):
                    entry = regions[ordered[neighbor]]
                    title = '이전' if label == '前' else '다음'
                    context.append(f'{title} 원문 ({location(entry)}, 기록 순서):\n{entry["source"]}')
            show_warnings(r['id'])
            context_box.configure(state='normal');context_box.delete('1.0','end')
            context_box.insert('1.0','\n\n'.join(context));context_box.configure(state='disabled');context_box.yview_moveto(0)
            source_box.configure(state='normal');source_box.delete('1.0','end')
            source_box.insert('1.0',r['source']);source_box.configure(state='disabled')
            target_box.configure(state='normal');target_box.delete('1.0','end');target_box.insert('1.0',edited.get(ids[0],r['translated']))
        quality_cache = {}
        name_filter = [None]
        def refresh():
            stash()
            # Recompute image blockers from current, saved decisions rather than
            # retaining a stale export failure after the user has resolved it.
            for key,r in regions.items():
                if not (r.get('image_pending') or r.get('image_overlay')):continue
                text=edited.get(key,r['translated']).strip()
                saved=saved_image_text.get(key)
                state=r.get('image_review_state','pending') if text==r['translated'].strip() else 'pending'
                if saved is not None:
                    state=('keep_original' if text=='[원본 이미지 유지]' else 'manual_text') if text==saved and text!=r['source'].strip() else 'pending'
                r['image_review_state']=state
                previous=issues_by_id.get(key,[])
                old_reasons={i.get('reason') for i in previous if i.get('code')=='image_reading_required' or (state=='keep_original' and is_layout_issue(i))}
                remaining=[i for i in previous if i.get('reason') not in old_reasons]
                layout_reasons[key]=[v for v in layout_reasons.get(key,[]) if v not in old_reasons]
                blocked=bool(r.get('image_pending')) and (state=='pending' or (r.get('image_location_required') and state!='keep_original'))
                if blocked:
                    reason='이미지 글자 위치 확인 필요 · 원본을 유지하려면 [원본 이미지 유지] 입력 후 저장' if r.get('image_location_required') else '이미지 판독 미완료 · 번역어 입력 후 수정 저장 필요'
                    remaining.append({'element_id':key,'code':'image_reading_required','reason':reason})
                    layout_reasons[key].append(reason)
                issues_by_id[key]=remaining
                if any(is_layout_issue(i) for i in remaining):layout_ids.add(key)
                else:layout_ids.discard(key)
                for cached in [k for k in quality_cache if k[0]==key]:quality_cache.pop(cached,None)
            if name_filter[0] and query.get() != name_filter[0]['source']:name_filter[0] = None
            previous_selection = selected[0]
            selected[0]=None
            target_box.configure(state='normal');target_box.delete('1.0','end');target_box.configure(state='disabled')
            source_box.configure(state='normal');source_box.delete('1.0','end');source_box.configure(state='disabled')
            context_box.configure(state='normal');context_box.delete('1.0','end');context_box.configure(state='disabled')
            show_warnings()
            tree.delete(*tree.get_children())
            approval_path = path.parent / 'residual_approvals.json'
            approval_records = json.loads(approval_path.read_text(encoding='utf-8')) if approval_path.exists() else {}
            counts = {'blocked': 0, 'done': 0, 'notes': 0, 'pending': 0, 'held': 0}
            for key,r in regions.items():
                current = {**r, 'translated': edited.get(key, r['translated']).strip()}
                state = decision_status(decisions, data['signature'], current, issues_by_id.get(key, []))
                blocked = key in layout_ids or bool(pending_residual(path.parent, data['signature'], current, approval_records))
                note = any(i.get('code') == 'source_note' for i in issues_by_id.get(key, []))
                done = state in ('수정 완료', '현재 번역 유지', '원문 불일치 확인')
                counts['blocked'] += blocked; counts['done'] += done; counts['notes'] += note
                counts['pending'] += state == '미확인'
                counts['held'] += state == '보류'
                if category.get() == '생성 차단' and not blocked:continue
                if category.get() == '검토 완료' and not done:continue
                if category.get() == '보류' and state != '보류':continue
                if category.get() == '원문 주석' and not note:continue
                if category.get() == '우선 검토' and done and not blocked:continue
                if not matches_review_search(r,edited.get(key,r['translated']),query.get(),name_filter[0]):continue
                current = {**r, 'translated': edited.get(key, r['translated']).strip()}
                special = category.get() in ('미해결 중요 오류', '참고 안내', '잔존 확인', '배치 영역 확인', '생성 차단', '검토 완료', '보류', '원문 주석')
                if category.get() == '잔존 확인' and not pending_residual(path.parent, data['signature'], current, approval_records):continue
                if category.get() == '배치 영역 확인' and key not in layout_ids | historical_layout_ids:continue
                historical = key in historical_layout_ids and key not in layout_ids
                cache_key = (key, edited.get(key, r['translated']))
                if cache_key not in quality_cache:
                    quality_cache[cache_key] = quality_reasons({**r, 'translated': cache_key[1]})
                reasons = list(quality_cache[cache_key])
                if historical:reasons.append('이전 배치 실패 기록 · 수정 후 재검사 권장')
                retained = approved(path.parent, data['signature'],
                    current, approval_records)
                if retained:
                    reasons = [reason for reason in reasons if reason != '일본어·한자 잔존 후보']
                    reasons.append('원어 유지 승인됨')
                reasons.extend(w['reason'] for w in term_warnings(r, edited.get(key,r['translated'])))
                if key in term_ids and not glossary.get('glossary'):reasons.append('지정 번역어 점검 후보')
                if edited.get(key,r['translated']) != r['translated']:reasons.append('수정됨 · 저장 후 반영')
                if r.get('draft_translated', r['translated']) != r.get('reviewed_translated', r['translated']):
                    reasons.append('2차 자동 수정 · 초벌과 비교 가능')
                reasons.extend(reason for reason in layout_reasons.get(key, [])
                               if not (retained and reason.startswith('일본어·한자 잔존:')))
                group = review_category({**r, 'translated': edited.get(key, r['translated'])}, issues_by_id.get(key, []),
                                        changed=key in edited and edited[key] != r['translated'])
                important = needs_priority_review(issues_by_id.get(key, []), blocked=blocked,
                    changed=key in edited and edited[key] != r['translated'])
                if category.get() == '미해결 중요 오류' and (not important or done and not blocked):continue
                if category.get() == '참고 안내' and (important or not reasons):continue
                if category.get() == '우선 검토':
                    if group not in ('판단 필요', '검수 미완료', '사용자 수정') and not layout_reasons.get(key):continue
                elif not special and category.get() != '전체' and category.get() != group:continue
                if not special and only.get() and not reasons:continue
                if not matches_review_search(r,edited.get(key,r['translated']),query.get(),name_filter[0]):continue
                tree.insert('', 'end', iid=key, values=(location(r),r['source'][:90], '[' + ('생성 전 확인' if blocked else '참고') + ' · ' + state + ' · ' + group + '] ' + ' / '.join(reasons)))
            if previous_selection and tree.exists(previous_selection):
                tree.selection_set(previous_selection);tree.see(previous_selection);select()
            summary.configure(text=f"생성 전 확인 {counts['blocked']}개 · 검토 완료 {counts['done']}개 · 미확인 {counts['pending']}개 · 보류 {counts['held']}개 · 원문 주석 {counts['notes']}개")
            result_count.configure(text=f'{category.get()} · 표시 {len(tree.get_children())}개' +
                                   (' · 해당 조건의 항목이 없습니다.' if not tree.get_children() else ''))
        tree.bind('<<TreeviewSelect>>',select)
        def search():
            name_filter[0]=None;refresh()
        ctk.CTkButton(controls,text='검색',width=70,command=search).pack(side='left',padx=8)
        only.configure(command=refresh)
        undo = []
        def bulk_replace():
            stash()
            dialog = ctk.CTkToplevel(window)
            dialog.title('단어 일괄 수정 · 전체 번역문')
            dialog.geometry('850x600')
            dialog.transient(window)
            find = ctk.CTkEntry(dialog, placeholder_text='찾을 표현');find.pack(fill='x',padx=12,pady=5)
            replacement = ctk.CTkEntry(dialog, placeholder_text='바꿀 표현');replacement.pack(fill='x',padx=12,pady=5)
            summary = ctk.CTkLabel(dialog,text='미리보기 후 적용할 문단을 선택하세요.');summary.pack()
            rows = ctk.CTkScrollableFrame(dialog);rows.pack(fill='both',expand=True,padx=12)
            candidates = []
            preview_inputs = [None]
            def preview():
                try:
                    found = replacement_preview(regions, edited, find.get(), replacement.get())
                except ValueError as exc:
                    show_error('일괄 수정',str(exc),parent=dialog);return
                preview_inputs[0] = (find.get(), replacement.get())
                candidates.clear()
                for child in rows.winfo_children():child.destroy()
                summary.configure(text=f"{len(found)}개 문단 · {sum(r['count'] for r in found)}곳 일치")
                for item in found:
                    check = ctk.CTkCheckBox(rows,text=f"{location(regions[item['id']])} · {item['count']}곳");check.pack(anchor='w',pady=4);check.select()
                    ctk.CTkLabel(rows,text='변경 전: '+item['before']+'\n변경 후: '+item['after'],wraplength=740,justify='left').pack(anchor='w')
                    candidates.append((item,check))
            def commit():
                if preview_inputs[0] != (find.get(), replacement.get()):
                    messagebox.showwarning('미리보기 필요','입력값이 바뀌었습니다. 미리보기를 다시 실행해 주세요.',parent=dialog);return
                chosen = [item for item,check in candidates if check.get()]
                if not chosen:return
                # Apply the displayed preview; editing inputs requires another preview.
                undo.append({item['id']: edited.get(item['id'],regions[item['id']]['translated']) for item in chosen})
                selected[0] = None
                edited.update({item['id']:item['after'] for item in chosen})
                refresh();target_box.delete('1.0','end');source_box.configure(state='normal');source_box.delete('1.0','end');source_box.configure(state='disabled')
                dialog.destroy()
            buttons = ctk.CTkFrame(dialog);buttons.pack(fill='x',pady=8)
            ctk.CTkButton(buttons,text='미리보기',command=preview).pack(side='left',padx=8)
            ctk.CTkButton(buttons,text='선택 항목 적용',command=commit).pack(side='left',padx=8)
            dialog.grab_set()
        def undo_bulk():
            if not undo:return
            if not messagebox.askyesno('일괄 수정 되돌리기','해당 문단을 직전 일괄 수정 이전 상태로 되돌릴까요? 이후 직접 수정한 내용도 되돌아갑니다.',parent=window):return
            stash();selected[0]=None;edited.update(undo.pop());refresh();target_box.delete('1.0','end')
        bulk_bar = ctk.CTkFrame(footer);bulk_bar.pack(fill='x')
        def compare_changes():
            stash()
            if not selected[0]:return
            r = regions[selected[0]]
            before = r.get('draft_translated', r['translated'])
            after = edited.get(r['id'], r['translated'])
            dialog = ctk.CTkToplevel(window);dialog.title('원문 · 1차 · 2차 · 현재 번역 비교');dialog.geometry('1300x600')
            dialog.grid_columnconfigure((0, 1, 2, 3), weight=1);dialog.grid_rowconfigure(1, weight=1)
            boxes = []
            for col, (label, text) in enumerate([('원문', r['source']), ('1차 번역', before), ('2차 번역', r.get('reviewed_translated', r['translated'])), ('현재 번역', after)]):
                ctk.CTkLabel(dialog, text=label).grid(row=0, column=col)
                box = ctk.CTkTextbox(dialog, wrap='word');box.grid(row=1, column=col, sticky='nsew', padx=5, pady=5)
                box.insert('1.0', text);box.tag_config('changed', background='#735b00', foreground='white');boxes.append(box)
            for left, right in ((1, 2), (2, 3)):
                for tag, a, b, c, d in change_spans(boxes[left].get('1.0','end-1c'), boxes[right].get('1.0','end-1c')):
                    if a != b:boxes[left].tag_add('changed', f'1.0+{a}c', f'1.0+{b}c')
                    if c != d:boxes[right].tag_add('changed', f'1.0+{c}c', f'1.0+{d}c')
            for box in boxes:box.configure(state='disabled')
        ctk.CTkButton(bulk_bar,text='변경 부분 비교',command=compare_changes).pack(side='left',padx=5)
        ctk.CTkButton(bulk_bar,text='단어 일괄 수정',command=bulk_replace).pack(side='left',padx=5)
        ctk.CTkButton(bulk_bar,text='일괄 수정 되돌리기',command=undo_bulk).pack(side='left',padx=5)
        def show_same_name():
            if not selected[0]:return
            names = [entry for entry in builder.relevant_entries(glossary, regions[selected[0]]['source'])
                     if entry.get('category') in ('person','place','organization','name')]
            if not names:
                messagebox.showinfo('고유명사 비교','이 문단에 등록된 고유명사가 없습니다. 용어집에 원어와 표준 번역어를 등록해 주세요.',parent=window);return
            dialog=ctk.CTkToplevel(window);dialog.title('비교할 고유명사 선택');dialog.geometry('450x300')
            rows=ctk.CTkScrollableFrame(dialog);rows.pack(fill='both',expand=True)
            def choose(entry):
                name_filter[0]=entry
                category.set('전체')
                query.delete(0,'end');query.insert(0,entry['source']);only.deselect();refresh();dialog.destroy()
            for entry in names:
                ctk.CTkButton(rows,text=entry['source']+' → '+entry['target'],command=lambda entry=entry:choose(entry)).pack(fill='x',pady=3)
            dialog.transient(window);dialog.grab_set()
        ctk.CTkButton(bulk_bar,text='같은 고유명사 보기',command=show_same_name).pack(side='left',padx=5)

        def save():
            stash()
            if any(not text.strip() for text in edited.values()):
                raise ValueError('빈 번역문은 저장할 수 없습니다.')
            for key,text in edited.items():
                save_edit(path,data,regions[key],text, purpose=purposes.get(key))
                if regions[key].get('image_pending') or regions[key].get('image_overlay'):saved_image_text[key]=text.strip()
        def keep_selected_image():
            key=selected[0]
            if not key or not (regions[key].get('image_pending') or regions[key].get('image_overlay')):
                messagebox.showinfo('이미지 선택','이미지 번역 또는 이미지 판독 확인 항목을 먼저 선택하세요.',parent=window)
                return
            try:
                text='[원본 이미지 유지]'
                save_edit(path,data,regions[key],text)
                edited[key]=text;saved_image_text[key]=text
                target_box.delete('1.0','end');target_box.insert('1.0',text)
                refresh()
            except (OSError,ValueError) as exc:show_error('이미지 유지 저장 오류',str(exc),parent=window)
        ctk.CTkButton(right,text='원본 이미지 유지 · 저장',command=keep_selected_image).grid(row=3,column=1,sticky='e',pady=3)
        def assign_title():
            from tkinter import simpledialog
            try:
                stash()
                key = selected[0]
                if not key:return
                if not regions[key].get('supports_title_body'):
                    raise ValueError('이 영역은 제목·본문 분리 지원 정보가 없습니다. 흰색 제목과 본문이 함께 있는 영역에서만 사용할 수 있습니다.')
                text = edited.get(key, regions[key]['translated']).strip()
                title = simpledialog.askstring('제목·본문 구분',
                    '번역문 맨 앞에서 제목으로 배치할 부분을 그대로 입력하세요.', parent=window)
                if title is None:return
                title = title.strip()
                if not title or not text.startswith(title):
                    raise ValueError('제목은 현재 번역문의 맨 앞부분과 정확히 같아야 합니다.')
                body = text[len(title):].lstrip(' :：\n\t')
                if not body:raise ValueError('제목 뒤에 본문이 있어야 합니다.')
                save()
                records = _read_edit_document(edits_path)
                record = records['edits'].setdefault(key, {'signature':data['signature'],
                    'source':regions[key]['source'], 'translated':text, 'protected':True})
                record.update(layout_parts=[title,body], layout_text=text)
                write_json_atomic(edits_path,records)
                messagebox.showinfo('저장 완료','제목과 본문의 대응을 저장했습니다. 배치 검사로 확인하세요.',parent=window)
            except (OSError,ValueError) as exc:
                show_error('제목 구분 오류',str(exc),parent=window)
        ctk.CTkButton(bulk_bar,text='제목·본문 구분',command=assign_title).pack(side='left',padx=5)
        def open_page_editor():
            try:
                save()
                from src.translation_page_editor import TranslationPageEditor
                def synchronize(texts):
                    selected[0] = None
                    edited.update(texts)
                    target_box.delete('1.0', 'end')
                    refresh()
                editor = TranslationPageEditor(window, path, data, edited, issues, synchronize)
                if selected[0]:
                    editor.show_page(regions[selected[0]]['page'] - 1)
                    editor.select(selected[0])
            except (OSError, ValueError, RuntimeError) as exc:
                show_error('번역 검토용 편집 화면', str(exc), parent=window)
        def approve_identical():
            nonlocal decisions
            if not selected[0]:return
            try:
                save()
                key=selected[0];base=regions[key]
                text=edited.get(key,base['translated'])
                def group_evidence(items):
                    return decision_evidence([{k:v for k,v in i.items() if k not in ('element_id', 'region_id')} for i in items])
                evidence=group_evidence(issues_by_id.get(key, []))
                rows=[{**r,'translated':edited.get(k,r['translated'])} for k,r in regions.items()
                      if r['page']==base['page'] and r['source']==base['source']
                      and edited.get(k,r['translated'])==text
                      and group_evidence(issues_by_id.get(k,[]))==evidence]
                if not messagebox.askyesno('동일 항목 확인',f'같은 페이지에서 원문·번역·검토 근거가 일치하는 {len(rows)}개를 확인 처리할까요? 잔존 승인과 배치 검사는 별도입니다.',parent=window):return
                decisions, _ = confirm_unchecked(path, data, rows, issues_by_id)
                refresh()
            except (OSError,ValueError) as exc:show_error('확인 저장 오류',str(exc),parent=window)
        ctk.CTkButton(bulk_bar,text='동일 항목 함께 확인',command=approve_identical).pack(side='left',padx=5)

        if Path(data.get('source_file', '')).suffix.lower() == '.pdf':
            ctk.CTkButton(bulk_bar, text='페이지로 번역 검토', command=open_page_editor).pack(side='left', padx=5)

        decision_bar = ctk.CTkFrame(footer)
        decision_bar.pack(fill='x')
        decision_choice = ctk.CTkOptionMenu(decision_bar, values=list(REVIEW_DECISIONS))
        decision_choice.pack(side='left', padx=5)
        def record_decision():
            nonlocal decisions
            if not selected[0]:return
            try:
                save()
                key = selected[0]
                visible = list(tree.get_children())
                following = visible[visible.index(key)+1:] + visible[:visible.index(key)] if key in visible else []
                decisions = save_decision(path, data, regions[key], edited.get(key, regions[key]['translated']), decision_choice.get(), issues_by_id.get(key, []))
                refresh()
                next_key = next((item for item in following if tree.exists(item)), None)
                if next_key:
                    tree.selection_set(next_key);tree.see(next_key);select()
            except (OSError, ValueError) as exc:
                show_error('검토 상태 저장 오류', str(exc), parent=window)
        ctk.CTkButton(decision_bar, text='검토 판단 저장', command=record_decision).pack(side='left', padx=5)
        def bulk_confirm():
            nonlocal decisions
            try:
                stash()
                rows = [{**regions[key], 'translated': edited.get(key, regions[key]['translated']).strip()}
                        for key in tree.get_children()]
                rows = [row for row in rows if decision_status(decisions, data['signature'], row,
                        issues_by_id.get(row['id'], [])) == '미확인']
                if not rows:
                    messagebox.showinfo('미확인 일괄 확인', '현재 목록에 미확인 항목이 없습니다.', parent=window)
                    return
                if not messagebox.askyesno('미확인 일괄 확인',
                        f"현재 검색·필터 목록의 미확인 {len(rows)}개를 ‘현재 번역 유지’로 처리할까요?\n"
                        '입력한 수정 내용도 저장합니다. 보류와 이미 확인한 항목은 유지합니다.\n'
                        '자동 검수 결과는 삭제하지 않으며 잔존 승인·배치 검사는 그대로 진행됩니다.', parent=window):
                    return
                save()
                decisions, count = confirm_unchecked(path, data, rows, issues_by_id)
                refresh()
                messagebox.showinfo('일괄 확인 완료', f'{count}개 항목의 확인을 저장했습니다.', parent=window)
            except (OSError, ValueError) as exc:
                show_error('일괄 확인 저장 오류', str(exc), parent=window)
        ctk.CTkButton(decision_bar, text='미확인 일괄 확인', command=bulk_confirm).pack(side='left', padx=5)
        def next_item():
            keys = list(tree.get_children())
            if not keys:return
            index = keys.index(selected[0]) + 1 if selected[0] in keys else 0
            key = keys[index % len(keys)]
            tree.selection_set(key); tree.see(key); select()
        ctk.CTkButton(decision_bar, text='다음 항목', width=90, command=next_item).pack(side='left', padx=5)
        ctk.CTkLabel(footer, text='판단 저장은 잔존 승인·배치 검사를 대신하지 않습니다.').pack()

        def save_ui():
            try:
                save();refresh();messagebox.showinfo('저장 완료','수정 기록을 저장했습니다. 검토 완료·결과 생성을 눌러 진행하세요.' if on_action else '수정 기록을 저장했습니다. 결과 재생성을 눌러 결과에 반영하세요.',parent=window)
            except (OSError,ValueError) as exc:show_error('저장 오류',str(exc),parent=window)
        def regenerate():
            try:
                save()
                if not confirm_residual():return
                if on_regenerate and on_regenerate(path,data) is False:return
                window.destroy()
            except (OSError,ValueError) as exc:show_error('재생성 오류',str(exc),parent=window)
        actions=ctk.CTkFrame(footer);actions.pack(fill='x',padx=12,pady=8)
        def import_saved_edits():
            try:
                stash()
                filename = ask_open_file(parent=window, title='저장된 수정 불러오기',
                                         filetypes=[('수정 기록 JSON', '*.json')])
                if not filename:return
                changes, skipped = saved_edits_preview(filename, regions, edited)
                if not changes:
                    messagebox.showinfo('저장된 수정 불러오기',
                        f'적용할 변경이 없습니다. 원문·영역 불일치 {skipped}개는 제외했습니다.', parent=window)
                    return
                dialog = ctk.CTkToplevel(window)
                dialog.title('저장된 수정 적용 전 비교');dialog.geometry('850x600')
                ctk.CTkLabel(dialog, text=f'변경 {len(changes)}개 · 원문·영역 불일치 제외 {skipped}개\n'
                    '적용하면 현재 수정 내용을 대체합니다. 확인 후 수정 저장을 눌러야 파일에 저장됩니다.').pack(pady=10)
                box = ctk.CTkTextbox(dialog, wrap='word');box.pack(fill='both', expand=True, padx=12)
                box.insert('1.0', '\n\n'.join(f"{location(regions[c['id']])} · {c['id']}\n현재: {c['before']}\n불러올 수정: {c['after']}" for c in changes))
                box.configure(state='disabled')
                def apply_import():
                    stash()
                    if any(edited.get(c['id'], regions[c['id']]['translated']) != c['before'] for c in changes):
                        show_error('불러오기', '비교 중 번역문이 변경되었습니다. 다시 불러오세요.', parent=dialog)
                        return
                    selected[0] = None
                    for change in changes:
                        edited[change['id']] = change['after']
                        purposes[change['id']] = change['purpose']
                    dialog.destroy();refresh()
                ctk.CTkButton(dialog, text='변경 적용', command=apply_import).pack(pady=10)
                dialog.transient(window);dialog.grab_set()
            except (OSError, ValueError) as exc:
                show_error('저장된 수정 불러오기 실패', str(exc), parent=window)
        ctk.CTkButton(actions, text='저장된 수정 불러오기', command=import_saved_edits).pack(side='left', padx=5)
        ctk.CTkLabel(footer,text='직접 수정 내용은 저장 후 보호됩니다. 재검수는 요청할 때만 진행하며 배치 검사는 유지됩니다.').pack()
        ctk.CTkButton(actions,text='수정 저장',command=save_ui).pack(side='left',padx=5)
        def approve_selected():
            try:
                save()
                key = selected[0]
                if not key:
                    return
                row = {**regions[key], 'translated': edited.get(key, regions[key]['translated']).strip()}
                terms = residual_terms(row['translated'])
                if not terms:
                    return
                dialog = ctk.CTkToplevel(window)
                dialog.title('유지할 원어 선택')
                dialog.geometry('460x440')
                dialog.transient(window)
                ctk.CTkLabel(dialog, text='의도적으로 남길 원어만 선택하세요.\n선택하지 않은 잔존 문자는 계속 검토 대상으로 남습니다.').pack(pady=12)
                frame = ctk.CTkScrollableFrame(dialog)
                frame.pack(fill='both', expand=True, padx=12)
                existing = retained_terms(path.parent, data['signature'], row)
                choices = {}
                for term in terms:
                    box = ctk.CTkCheckBox(frame, text=term)
                    box.pack(anchor='w', pady=5)
                    if term in existing:
                        box.select()
                    choices[term] = box
                def commit():
                    try:
                        approve(path.parent, data['signature'], row,
                                [term for term, box in choices.items() if box.get()])
                    except (OSError, ValueError) as exc:
                        show_error('승인 오류', str(exc), parent=dialog)
                        return
                    dialog.destroy()
                    refresh()
                ctk.CTkButton(dialog, text='선택한 원어만 승인', command=commit).pack(pady=10)
                dialog.wait_visibility()
                dialog.grab_set()
            except (OSError, ValueError) as exc:
                show_error('승인 오류', str(exc), parent=window)
        ctk.CTkButton(controls,text='유지할 원어 선택',command=approve_selected).pack(side='left',padx=5)
        if on_action:
            def action(kind):
                try:
                    save()
                    if kind == 'generate' and export_failure.get('translations') and not export_failure.get('retry_allowed'):
                        current = {key: edited.get(key, r['translated']).strip() for key, r in regions.items()}
                        failed = export_failure['translations']
                        if all(current[key] == failed.get(key, '').strip() for key in current):
                            messagebox.showwarning('수정 후 다시 생성',
                                '직전 생성에 실패한 번역문과 동일합니다. 해당 영역을 수정하거나 ‘저장 후 배치 검사’를 실행하세요.\n검사가 통과하면 같은 번역문으로 다시 생성할 수 있습니다. 저장한 수정 내용은 보존됩니다.', parent=window)
                            return
                    if kind == 'generate' and not confirm_residual():return
                    if on_action(kind) is False:return
                    window.destroy()
                except (OSError, ValueError) as exc:
                    show_error('저장 오류', str(exc), parent=window)
            def postpone():
                if messagebox.askyesno('최종 검토 보류', '저장하지 않은 수정은 사라집니다. 검토를 보류할까요?', parent=window):
                    on_action(None)
                    window.destroy()
            window.protocol('WM_DELETE_WINDOW', postpone)
            ctk.CTkButton(actions,text='미완료 항목 재검수',command=lambda: action('retry')).pack(side='left',padx=5)
            if not is_xlsx:
                ctk.CTkButton(actions,text='저장 후 배치 검사',command=lambda: action('check')).pack(side='left',padx=5)
            ctk.CTkButton(actions,text=('검토 완료·XLSX 생성' if is_xlsx else '검토 완료·형식 선택 및 생성'),command=lambda: action('generate')).pack(side='left',padx=5)

        else:
            ctk.CTkButton(actions,text=f'{output_label} 재생성',command=regenerate).pack(side='left',padx=5)
        def confirm_residual():
            refresh()
            image_blocks=[key for key,items in issues_by_id.items()
                          if any(i.get('code')=='image_reading_required' for i in items)]
            if image_blocks:
                category.set('생성 차단');query.delete(0,'end');refresh()
                key=next((k for k in image_blocks if tree.exists(k)),None)
                if key:tree.selection_set(key);tree.see(key);select()
                messagebox.showwarning('이미지 확인 필요',f'이미지 판독·위치 미확정 {len(image_blocks)}개를 확인하고 수정 저장해 주세요.',parent=window)
                return False
            approval_path = path.parent / 'residual_approvals.json'
            approval_records = json.loads(approval_path.read_text(encoding='utf-8')) if approval_path.exists() else {}
            pending = [{**r, 'translated': edited.get(key, r['translated']).strip()}
                       for key, r in regions.items() if pending_residual(path.parent, data['signature'],
                           {**r, 'translated': edited.get(key, r['translated']).strip()}, approval_records)]
            if not pending:return True
            category.set('잔존 확인');query.delete(0, 'end');refresh()
            examples = '\n'.join(f"{location(r)}: {edited.get(r['id'],r['translated'])[:80]}" for r in pending[:5])
            messagebox.showwarning('일본어·한자 잔존 확인',
                f'{len(pending)}개 영역을 확인해야 합니다.\n{examples}\n\n직접 수정하거나 해당 문장을 선택해 원어 유지 승인을 해 주세요.', parent=window)
            return False
        refresh()
        first = next((key for key in layout_reasons if tree.exists(key)), None)
        if first and tree.exists(first):
            tree.selection_set(first);tree.see(first);select()
        return window
