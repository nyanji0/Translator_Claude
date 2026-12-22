"""Optional review/edit window for a saved series glossary."""
import hashlib
import re
import unicodedata
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from src.error_dialog import show_error
import customtkinter as ctk
from src.glossary.loader import GlossaryLoader, normalize_glossary, save_document
from src.glossary.extractor import prepare_missing_reviews, ORDINARY_KATAKANA
from src.glossary.preflight import preflight, exact_original_annotation
from src.residual_review import mixed_latin_hangul


def glossary_audit(document):
    """Advisory only: never change a user's terminology automatically."""
    entries = document['glossary']
    issues = []
    owners = {}
    for entry in entries:
        reasons = []
        if entry['status'] != 'approved': reasons.append('미확정 후보')
        if entry['confidence'] == 'low': reasons.append('낮은 추출 신뢰도')
        if not entry.get('context'):
            reasons.append('원문 근거 없음: 승인 상태와 별개로 번역어 의미를 확인하세요.')
        if entry.get('context') and not any(term in entry['context'] for term in [entry['source'], *entry['aliases']]):
            reasons.append('원문 근거에서 원어·별칭을 찾지 못했습니다.')
        if entry.get('scope_include') or entry.get('scope_exclude'):
            reasons.append('문맥 범위 제한 적용: 해당 원문 영역의 포함·제외 키워드 기준')
        source = unicodedata.normalize('NFKC', entry['source'])
        if source not in ORDINARY_KATAKANA and re.search(r'[ァ-ヺー]{2,}', source):
            reasons.append('이름·외래어 표기 확인 (짧은 이름·직업명 포함)')
        if entry['category'].casefold() in ('person', 'character', 'name', '인물', '인명'):
            reasons.append('인명·호칭 번역 확인')
        related = [other['source'] for other in entries if other is not entry
                   and len(source) >= 2
                   and source != unicodedata.normalize('NFKC', other['source'])
                   and (source in unicodedata.normalize('NFKC', other['source'])
                        or (len(unicodedata.normalize('NFKC', other['source'])) >= 2
                            and unicodedata.normalize('NFKC', other['source']) in source))]
        if related:
            reasons.append('짧은 이름·복합어의 번역 일관성 확인: ' + ', '.join(related[:5]))
        if re.search(r'[ぁ-ヺ一-龥]', entry['target']) and not exact_original_annotation(entry) and not entry.get('allow_original'):
            reasons.append('번역어에 일본어·한자 포함')
        if mixed_latin_hangul(entry['target']): reasons.append('한글·영문 혼합 표기')
        for term in [entry['source'], *entry['aliases']]:
            key = term.casefold()
            if key in owners and owners[key] != entry['target']:
                reasons.append(f'원어·별칭 번역 충돌: {term} → {owners[key]} / {entry["target"]}')
            owners.setdefault(key, entry['target'])
        if reasons: issues.append({'source': entry['source'], 'reason': ' / '.join(reasons)})
    return issues + preflight(document)


class GlossaryEditor(ctk.CTkToplevel):
    def __init__(self, parent, path, on_saved=None, on_continue=None, on_cancel=None):
        super().__init__(parent)
        self.path = Path(path).resolve()
        self.document = GlossaryLoader().load(self.path)
        prepare_missing_reviews(self.document)
        self.original_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.on_continue = on_continue
        self.on_cancel = on_cancel
        self.protocol("WM_DELETE_WINDOW", self._close_review)
        self.on_saved = on_saved
        self.selected_index = None
        self.selected_review = None
        self.title(f'시리즈 용어집 검토 — {self.path.name}')
        self.geometry('1000x780')
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        header = ctk.CTkFrame(self)
        header.grid(row=0, column=0, padx=16, pady=10, sticky='ew')
        header.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(header, text='용어집 제목').grid(row=0, column=0, padx=8, pady=8)
        self.title_entry = ctk.CTkEntry(header)
        self.title_entry.grid(row=0, column=1, padx=8, pady=8, sticky='ew')
        self.title_entry.insert(0, self.document.get('series_name') or self.path.stem.removesuffix('-glossary'))
        from src.local_chat import open_local_chat
        ctk.CTkButton(header, text='◧ AI 패널 열기/접기', width=150,
            command=lambda: open_local_chat(self, context_provider=self._chat_context)).grid(
                row=0, column=2, padx=8, pady=8, sticky='e')
        ctk.CTkLabel(header, text='용어 수정은 「항목 반영·확정」 후 저장하세요. 제목은 「파일 저장」 시 반영되며 저장 위치와 파일명을 선택할 수 있습니다.').grid(row=1, column=0, columnspan=2, padx=8, pady=5, sticky='w')
        self.search_entry = ctk.CTkEntry(header, placeholder_text='원어·번역어·별칭 검색')
        self.search_entry.grid(row=2, column=0, padx=8, pady=5, sticky='ew')
        self.search_entry.bind('<KeyRelease>', lambda _event: self._refresh())
        self.audit_only = ctk.CTkCheckBox(header, text='정비 후보만 보기', command=self._refresh)
        self.audit_only.grid(row=2, column=1, padx=8, pady=5, sticky='w')
        self.tree = ttk.Treeview(self, columns=('source', 'target', 'category', 'confidence', 'status'), show='headings', selectmode='browse')
        for key, label in [('source', '원어'), ('target', '한국어 번역어'), ('category', '분류'), ('confidence', '신뢰도'), ('status', '검토 상태')]:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=170 if key in ('source', 'target') else 110)
        self.tree.grid(row=1, column=0, padx=16, pady=5, sticky='nsew')
        self.tree.bind('<<TreeviewSelect>>', self._select)
        form = ctk.CTkFrame(self)
        form.grid(row=2, column=0, padx=16, pady=6, sticky='ew')
        form.grid_columnconfigure((1, 3), weight=1)
        self.fields = {}
        for i, (key, label) in enumerate([('source', '원어'), ('target', '한국어 번역어'), ('category', '분류'),
                                        ('aliases', '별칭 (쉼표 구분)'), ('translation_note', '번역 지침'), ('context', '원문 근거')]):
            row, col = divmod(i, 2)
            ctk.CTkLabel(form, text=label).grid(row=row, column=col*2, padx=8, pady=5)
            entry = ctk.CTkEntry(form)
            entry.grid(row=row, column=col*2+1, padx=8, pady=5, sticky='ew')
            self.fields[key] = entry
        ctk.CTkLabel(form, text='신뢰도').grid(row=3, column=0, padx=8, pady=5)
        self.confidence = ctk.CTkComboBox(form, values=['high', 'medium', 'low'], state='readonly')
        self.confidence.set('medium')
        self.confidence.grid(row=3, column=1, padx=8, pady=5, sticky='ew')
        ctk.CTkLabel(form, text='용어 적용 방식').grid(row=3, column=2, padx=8, pady=5)
        self.application_mode = ctk.CTkComboBox(form, values=['강제 적용', '문맥 참고'], state='readonly')
        self.application_mode.set('강제 적용')
        self.application_mode.grid(row=3, column=3, padx=8, pady=5, sticky='ew')
        self.override_rulebook = ctk.CTkCheckBox(form, text='공통(룰북)보다 이 번역어 우선 — 시리즈 예외')
        self.override_rulebook.grid(row=4, column=0, columnspan=4, padx=8, pady=5, sticky='w')
        self.allow_original = ctk.CTkCheckBox(form, text='이 항목의 일본어·한자 번역어를 의도적으로 유지')
        self.allow_original.grid(row=5, column=0, columnspan=4, padx=8, pady=5, sticky='w')
        for col, (key, label) in enumerate([('scope_include', '적용 문맥 (쉼표, 하나 이상)'), ('scope_exclude', '제외 문맥 (쉼표)')]):
            ctk.CTkLabel(form, text=label).grid(row=6, column=col*2, padx=8, pady=5)
            widget = ctk.CTkEntry(form);widget.grid(row=6, column=col*2+1, sticky='ew', padx=8)
            self.fields[key] = widget
        actions = ctk.CTkFrame(self)
        actions.grid(row=3, column=0, padx=16, pady=6, sticky='ew')
        for col, (label, command) in enumerate([('새 항목', self._new), ('항목 반영·확정', self._upsert),
                                               ('전체 항목 반영·확정', self._approve_all),
                                               ('선택 항목 삭제', self._delete), ('파일 저장', self._save)]):
            ctk.CTkButton(actions, text=label, command=command).grid(row=0, column=col, padx=8, pady=8)
        if on_continue:
            ctk.CTkButton(actions, text='저장 후 번역 진행', command=self._continue_translation).grid(row=1, column=3, columnspan=2, padx=8, pady=8)
            ctk.CTkButton(actions, text='나중에 진행', command=self._close_review).grid(row=1, column=0, padx=8, pady=8)
        self.review = ctk.CTkTextbox(self, height=130)
        self.review.grid(row=4, column=0, padx=16, pady=(4, 12), sticky='ew')
        self._refresh()
        self.after(100, self._activate)

    def _close_review(self):
        if self.on_cancel:
            self.on_cancel()
        self.destroy()

    def _chat_context(self):
        import json
        return json.dumps({key: widget.get().strip() for key, widget in self.fields.items()},
                          ensure_ascii=False, indent=2)

    def _continue_translation(self):
        issues = preflight(self.document)
        if issues:
            show_error('용어집 사전 검증', '다음 항목을 수정·삭제한 후 진행하세요.\n' +
                                 '\n'.join(f"{i['source']}: {i['reason']}" for i in issues[:10]), parent=self)
            return
        if self._save():
            self.on_continue(str(self.path))
            self.on_cancel = None
            self.destroy()

    def _activate(self):
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    def _refresh(self):
        self.document = normalize_glossary(self.document)
        self.tree.delete(*self.tree.get_children())
        audit = glossary_audit(self.document)
        candidates = {item.get('source') for item in [*audit, *self.document['needs_review']]}
        query = self.search_entry.get().strip().casefold() if hasattr(self, 'search_entry') else ''
        for i, entry in enumerate(self.document['glossary']):
            if query not in (' '.join([entry['source'],entry['target'],*entry['aliases']])).casefold():
                continue
            if hasattr(self, 'audit_only') and self.audit_only.get() and entry['source'] not in candidates:
                continue
            self.tree.insert('', 'end', iid=str(i), values=(entry['source'], entry['target'], entry['category'],
                entry['confidence'], '확정' if entry['status'] == 'approved' else '자동 추출 후보'))
        sources = {entry['source'] for entry in self.document['glossary']}
        for i, item in enumerate(self.document['needs_review']):
            if item.get('kind') != 'missing_katakana' or item['source'] in sources:
                continue
            if query not in item['source'].casefold():
                continue
            self.tree.insert('', 'end', iid=f'review:{i}', values=(item['source'],
                item.get('candidate') or '번역어 직접 입력', 'other', 'low', '추가 검토 후보'))
        self.review.configure(state='normal')
        self.review.delete('1.0', 'end')
        automatic = [{'source': r['source'], 'reason': '자동 정리: 독립 항목 우선으로 중복 별칭 제외 — ' + r['alias']}
                     for r in self.document['metadata'].get('automatic_adjustments', [])
                     if r.get('kind') == 'canonical_over_alias']
        automatic += [{'source': e['source'], 'reason': '자동 확인: 정확한 원어 괄호 병기 허용'}
                      for e in self.document['glossary'] if exact_original_annotation(e)]
        issues = [*automatic, *self.document['needs_review'], *audit]
        self.review.insert('1.0', '\n'.join(f"{item.get('source', '')}: {item.get('reason', '')} "
            f"{item.get('candidate', '')}" for item in issues) or '추가 추출 검토 메모 없음')
        self.review.configure(state='disabled')

    def _new(self):
        self.selected_index = None
        self.selected_review = None
        self.tree.selection_remove(*self.tree.selection())
        for entry in self.fields.values():
            entry.delete(0, 'end')
        self.confidence.set('medium')
        self.application_mode.set('강제 적용')
        self.override_rulebook.deselect()
        if hasattr(self, 'allow_original'):
            self.allow_original.deselect()

    def _select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        self.selected_review = None
        if selection[0].startswith('review:'):
            self.selected_index = None
            self.selected_review = int(selection[0].split(':')[1])
            item = self.document['needs_review'][self.selected_review]
            entry = dict(source=item['source'], target=item.get('candidate', ''), aliases=[], category='other',
                         confidence='low', context=item.get('context', ''), translation_note='')
        else:
            self.selected_index = int(selection[0])
            entry = self.document['glossary'][self.selected_index]
        for key, widget in self.fields.items():
            widget.delete(0, 'end')
            widget.insert(0, ', '.join(entry['aliases']) if key == 'aliases' else entry.get(key, ''))
        self.application_mode.set('문맥 참고' if entry.get('application_mode') == 'reference' else '강제 적용')
        self.confidence.set(entry['confidence'])
        self.override_rulebook.select() if entry.get('override_rulebook') else self.override_rulebook.deselect()
        if hasattr(self, 'allow_original'):
            self.allow_original.select() if entry.get('allow_original') else self.allow_original.deselect()

    def _upsert(self):
        try:
            entry = {key: widget.get().strip() for key, widget in self.fields.items()}
            entry['application_mode'] = 'reference' if self.application_mode.get() == '문맥 참고' else 'required'
            entry['aliases'] = [a.strip() for a in entry['aliases'].split(',') if a.strip()]
            entry.update(confidence=self.confidence.get(), status='approved', override_rulebook=bool(self.override_rulebook.get()))
            entry['allow_original'] = bool(self.allow_original.get()) if hasattr(self, 'allow_original') else False
            entries = list(self.document['glossary'])
            old_source = None
            if self.selected_index is None:
                if self.selected_review is not None:
                    old_source = self.document['needs_review'][self.selected_review]['source']
                entries.append(entry)
            else:
                old_source = entries[self.selected_index]['source']
                entries[self.selected_index] = entry
            data = normalize_glossary({**self.document, 'glossary': entries})
            data['needs_review'] = [i for i in data['needs_review'] if i.get('source') not in (old_source, entry['source'])]
            self.document = data
            self._refresh()
            self._new()
            return True
        except ValueError as exc:
            show_error('용어 항목 오류', str(exc), parent=self)
            return False

    def _approve_all(self):
        # Apply the active form first; invalid input must not approve other rows.
        has_input = any(widget.get().strip() for widget in self.fields.values())
        if self.selected_index is not None or has_input or self.override_rulebook.get():
            if not self._upsert():
                return
        data = normalize_glossary(self.document)
        sources = {entry['source'] for entry in data['glossary']}
        for entry in data['glossary']:
            entry['status'] = 'approved'
        data['needs_review'] = [item for item in data['needs_review'] if item.get('source') not in sources]
        self.document = data
        self._refresh()
        self._new()

    def _delete(self):
        if self.selected_review is not None:
            self.document['needs_review'].pop(self.selected_review)
            self._new()
            self._refresh()
            return
        if self.selected_index is None:
            return
        source = self.document['glossary'].pop(self.selected_index)['source']
        self.document['needs_review'] = [i for i in self.document['needs_review'] if i.get('source') != source]
        self._refresh()
        self._new()

    def _save(self):
        try:
            values = {key: widget.get().strip() for key, widget in self.fields.items()}
            if self.selected_index is None:
                dirty = any(values.values()) or bool(self.override_rulebook.get())
            else:
                entry = self.document['glossary'][self.selected_index]
                dirty = any(value != (', '.join(entry['aliases']) if key == 'aliases' else entry.get(key, ''))
                            for key, value in values.items()) or self.confidence.get() != entry['confidence'] or bool(self.override_rulebook.get()) != entry.get('override_rulebook', False)
            expected_mode = (self.document['glossary'][self.selected_index].get('application_mode', 'required')
                             if self.selected_index is not None else 'required')
            selected_mode = 'reference' if self.application_mode.get() == '문맥 참고' else 'required'
            dirty = dirty or selected_mode != expected_mode
            if dirty:
                raise ValueError('입력한 수정 내용을 먼저 「항목 반영·확정」으로 반영해 주세요.')
            if hasattr(self, 'allow_original') and bool(self.allow_original.get()) != (self.document['glossary'][self.selected_index].get('allow_original', False) if self.selected_index is not None else False):
                raise ValueError('원어 유지 선택을 먼저 「항목 반영·확정」으로 반영해 주세요.')
            title = self.title_entry.get().strip()
            if not title:
                raise ValueError('용어집 제목을 입력해 주세요.')
            selected = filedialog.asksaveasfilename(parent=self, title='용어집 저장 위치 선택',
                initialdir=str(self.path.parent), initialfile=self.path.name,
                defaultextension='.json', filetypes=[('JSON 용어집', '*.json')])
            if not selected:
                return
            destination = Path(selected).resolve()
            if destination == self.path and hashlib.sha256(self.path.read_bytes()).hexdigest() != self.original_hash:
                raise ValueError('다른 작업에서 용어집이 변경되었습니다. 창을 닫고 다시 열어 주세요.')
            document = normalize_glossary({**self.document, 'series_name': title})
            save_document(destination, document)
            self.path, self.document = destination, document
            self.original_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
            self.title(f'시리즈 용어집 검토 — {title} ({self.path.name})')
            if self.on_saved:
                self.on_saved(str(self.path))
            if self.on_continue:
                return True
            messagebox.showinfo('저장 완료', '용어집을 저장했습니다. 「용어집 변경 적용」으로 재실행하면 적용 용어가 달라진 영역을 재번역합니다. 첫 실행은 새 캐시를 구성합니다.', parent=self)
            return True
        except (OSError, ValueError) as exc:
            show_error('저장 실패', str(exc), parent=self)
