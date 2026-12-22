"""Transactional editing of existing PDF files, independent of translation caches."""
import re
import math
import os
import tempfile
from pathlib import Path

import fitz


class PdfEditorDocument:
    def __init__(self, path):
        self.source = Path(path).resolve()
        self.doc = fitz.open(self.source)
        if self.doc.needs_pass or not self.doc.is_pdf:
            self.doc.close()
            raise ValueError('암호가 없는 PDF 파일을 선택해 주세요.')
        if self.doc.get_ocgs() or self.doc.get_sigflags() > 0:
            self.doc.close()
            raise ValueError('서명 또는 OCG 레이어가 있는 PDF는 현재 편집을 지원하지 않습니다.')
        self.undo_stack, self.redo_stack = [], []
        self.dirty = False

    def close(self):
        self.doc.close()

    def items(self, page_number, kind):
        page = self.doc[page_number]
        if kind == 'image':
            return [dict(item, kind='image') for item in page.get_image_info(xrefs=True)]
        result = []
        for block in page.get_text('dict')['blocks']:
            if block['type'] != 0:
                continue
            spans = [s for line in block['lines'] for s in line['spans']]
            if not spans:
                continue
            dominant = max(spans, key=lambda s: len(s['text']))
            result.append({'kind': 'text', 'bbox': block['bbox'],
                'text': '\n'.join(''.join(s['text'] for s in line['spans']) for line in block['lines']),
                'size': dominant['size'], 'color': dominant['color'],
                'mixed_style': len({(s['font'], round(s['size'], 2), s['color'], s['flags'], s.get('alpha',255)) for s in spans if s['text'].strip()}) > 1,
                'flags': dominant['flags'], 'alpha': dominant.get('alpha',255),
                'horizontal': all(tuple(line['dir']) == (1., 0.) for line in block['lines'])})
        return result

    def paragraph(self, number, item):
        """Conservatively join adjacent same-style blocks within one column/panel."""
        if not item['horizontal'] or item.get('mixed_style'):
            return item
        if any(re.match(r'\s*(?:[■●◆・*•]|[0-9]+[.)])', line) for line in item['text'].splitlines()[1:]):
            return item
        page = self.doc[number]
        blocks = self.items(number, 'text')
        members = [item]
        obstacles = [fitz.Rect(d['rect']) + (-.2,-.2,.2,.2) for d in page.get_drawings()]
        obstacles += [fitz.Rect(i['bbox']) for i in page.get_image_info()]
        obstacles += [fitz.Rect(l['from']) * page.derotation_matrix for l in page.get_links()]
        changed = True
        while changed:
            changed = False
            ordered = sorted(members, key=lambda x:x['bbox'][1])
            for other in blocks:
                if other in members or not other['horizontal'] or other.get('mixed_style'):
                    continue
                if any(other.get(k) != item.get(k) for k in ('color','flags','alpha')) or abs(other['size']-item['size'])>.1:
                    continue
                a,b = sorted([other,ordered[0] if other['bbox'][1]<ordered[0]['bbox'][1] else ordered[-1]],key=lambda x:x['bbox'][1])
                ra,rb=fitz.Rect(a['bbox']),fitz.Rect(b['bbox'])
                if not (0 <= rb.y0-ra.y1 <= item['size']*.65 and abs(ra.x0-rb.x0)<=2):
                    continue
                # Headings, list items and paragraph endings are separate units.
                if re.search(r'[。.!?！？:]$',a['text'].strip()) or re.match(r'\s*(?:[■●◆・*•]|[0-9]+[.)])',b['text']):
                    continue
                union=ra|rb
                gap=fitz.Rect(union.x0,ra.y1,union.x1,rb.y0)
                if any((o.intersects(gap) and not o.contains(union)) or (o.contains(ra)!=o.contains(rb)) for o in obstacles):
                    continue
                if any(fitz.Rect(x['bbox']).intersects(union) for x in blocks if x not in members and x!=other):
                    continue
                members.append(other);changed=True;break
        members.sort(key=lambda x:(x['bbox'][1],x['bbox'][0]))
        box=fitz.Rect(members[0]['bbox'])
        for m in members[1:]:box |= fitz.Rect(m['bbox'])
        return {**item, 'bbox':tuple(box), 'members':members,
                'text':' '.join(m['text'].replace('\n',' ').strip() for m in members), 'paragraph':True}

    def paragraph_bounds(self, number, item, text, size):
        return self._replacement_bounds(number, {**item,'size':size}, text)

    @staticmethod
    def rectangle(page, values):
        if not all(math.isfinite(float(v)) for v in values):
            raise ValueError('위치와 크기는 유한한 숫자여야 합니다.')
        rect = fitz.Rect(values)
        if rect.is_empty or not (page.rect * page.derotation_matrix).contains(rect):
            raise ValueError('편집 영역은 페이지 안에 있어야 합니다.')
        return rect

    def _change(self, action):
        if getattr(self, '_bulk_transaction', False):
            action(self.doc)
            return
        before = self.doc.tobytes()
        candidate = fitz.open(stream=before, filetype='pdf')
        try:
            action(candidate)
        except Exception:
            candidate.close()
            raise
        self.undo_stack.append((before, self.dirty))
        self.undo_stack = self.undo_stack[-10:]
        self.redo_stack.clear()
        self.doc.close()
        self.doc, self.dirty = candidate, True

    def undo(self, redo=False):
        source, destination = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if not source:
            return
        data, dirty = source.pop()
        destination.append((self.doc.tobytes(), self.dirty))
        self.doc.close()
        self.doc = fitz.open(stream=data, filetype='pdf')
        self.dirty = dirty

    def edit_text(self, page_number, item, text, bounds, size):
        font = fitz.Font('korea')
        unsupported = sorted({ord(c) for c in text if c not in '\n\r\t' and
                              (ord(c) < 32 or ord(c) > 0xffff or not font.has_glyph(ord(c)))})
        if unsupported:
            codes = ', '.join(f'U+{code:04X}' for code in unsupported[:8])
            raise ValueError(f'기본 글꼴에서 지원하지 않는 문자가 있습니다 ({codes}). 해당 문자를 바꿔 주세요.')
        if not math.isfinite(size) or not 1 <= size <= 200:
            raise ValueError('글자 크기는 1~200pt로 입력해 주세요.')
        if item and not item['horizontal']:
            raise ValueError('회전·세로쓰기 텍스트는 현재 편집을 지원하지 않습니다.')
        if item:
            original = fitz.Rect(item['bbox'])
            page = self.doc[page_number]
            if any((fitz.Rect(link['from']) * page.derotation_matrix).intersects(original)
                   for link in page.get_links()):
                raise ValueError('하이퍼링크와 겹치는 텍스트는 링크 보호를 위해 교체·삭제할 수 없습니다.')
            if any(fitz.Rect(other['bbox']).intersects(original) and other not in item.get('members', [item])
                   for other in self.items(page_number, 'text')):
                raise ValueError('다른 텍스트와 겹친 영역은 안전하게 교체할 수 없습니다.')
        def action(doc):
            page = doc[page_number]
            rect = self.rectangle(page, bounds)
            if page.annots() and any(a.type[0] == fitz.PDF_ANNOT_REDACT for a in page.annots()):
                raise ValueError('적용되지 않은 삭제 주석이 있는 페이지는 편집할 수 없습니다.')
            if item:
                for member in item.get('members', [item]):
                    page.add_redact_annot(member['bbox'], fill=False, cross_out=False)
                page.apply_redactions(images=0, graphics=0, text=0)
            if text.strip():
                # Verify the CJK PDF encoding as well as the font's glyph coverage.
                with fitz.open() as probe:
                    sample = probe.new_page(width=rect.width, height=rect.height)
                    available = sample.insert_textbox(sample.rect, text, fontname='korea', fontsize=size)
                    if available >= 0 and ''.join(sample.get_text().split()) != ''.join(text.split()):
                        raise ValueError('입력한 텍스트를 PDF에 정확하게 기록할 수 없습니다. 특수문자를 확인해 주세요.')
                color = item['color'] if item else 0
                rgb = tuple(((color >> shift) & 255) / 255 for shift in (16, 8, 0))
                available = page.insert_textbox(rect, text, fontname='korea', fontsize=size, color=rgb)
                if available < 0:
                    raise ValueError('텍스트가 영역에 들어가지 않습니다. 높이·폭을 늘리거나 글자 크기를 줄여 주세요.')
        self._change(action)

    @staticmethod
    def search_pattern(query):
        if not query or not query.strip():
            raise ValueError('찾을 글자를 입력해 주세요.')
        # Match only extraction line breaks; never cross unrelated blocks.
        return re.compile(r'(?:\r?\n)?'.join(re.escape(c) for c in query))

    def find_text(self, query):
        pattern = self.search_pattern(query)
        return [(number, item) for number in range(len(self.doc))
                for item in self.items(number, 'text') if pattern.search(item['text'])]

    def find_matches(self, query):
        pattern = self.search_pattern(query)
        result = []
        for number, item in self.find_text(query):
            matches = list(pattern.finditer(item['text']))
            boxes = self.doc[number].search_for(query, clip=fitz.Rect(item['bbox']))
            # Multiple rectangles can represent one wrapped occurrence.
            for index, match in enumerate(matches):
                box = boxes[index] if len(boxes) == len(matches) else item['bbox']
                result.append((number, dict(item, match_bbox=tuple(box), match_start=match.start())))
        return result

    def _replacement_bounds(self, number, item, text):
        original = fitz.Rect(item['bbox'])
        if not text.strip():
            return original
        page = self.doc[number]
        limit = page.rect * page.derotation_matrix
        obstacles = [fitz.Rect(i['bbox']) for i in self.items(number, 'text') if i not in item.get('members', [item]) and tuple(i['bbox']) != tuple(item['bbox'])]
        obstacles += [fitz.Rect(i['bbox']) for i in page.get_image_info()]
        obstacles += [fitz.Rect(l['from']) * page.derotation_matrix for l in page.get_links()]
        obstacles += [fitz.Rect(a.rect) * page.derotation_matrix for a in page.annots() or []]
        obstacles += [fitz.Rect(w.rect) * page.derotation_matrix for w in page.widgets() or []]
        obstacles += [fitz.Rect(d['rect']) + (-.5,-.5,.5,.5) for d in page.get_drawings()]
        size = item['size']
        growth = [(0,0),(size*.5,0),(size,0),(size, size*2),(size*2,size*4)]
        if item.get('paragraph'):
            growth += [(size*2,size*8),(size*4,size*8),(size*4,size*12)]
        for dy, dx in growth:
            rect = fitz.Rect(original.x0,original.y0,min(limit.x1,original.x1+dx),min(limit.y1,original.y1+dy))
            extensions = [fitz.Rect(original.x1,original.y0,rect.x1,rect.y1),
                          fitz.Rect(original.x0,original.y1,rect.x1,rect.y1)]
            if any(any(not area.is_empty and area.intersects(o) for area in extensions)
                   for o in obstacles if not o.contains(original)):
                continue
            # Never extend beyond a surrounding panel.
            if any(o.contains(original) and not o.contains(rect) for o in obstacles):
                continue
            with fitz.open() as probe:
                sample=probe.new_page(width=rect.width,height=rect.height)
                if sample.insert_textbox(sample.rect,text,fontname='korea',fontsize=size)>=0:
                    return rect
        raise ValueError('주변 영역을 침범하지 않고 수정 문장을 배치할 수 없습니다. 직접 편집으로 영역을 조정해 주세요.')

    def replace_all(self, query, replacement, *, progress=None, cancel=None):
        hits = self.find_text(query)
        if query == replacement or not hits:
            return 0
        pattern = self.search_pattern(query)
        before = self.doc.tobytes()
        trial = object.__new__(PdfEditorDocument)
        trial.doc = fitz.open(stream=before, filetype='pdf')
        trial._bulk_transaction = True
        count = 0
        try:
            for index, (number, item) in enumerate(hits):
                if cancel and cancel():raise ValueError('사용자가 취소했습니다.')
                if item.get('mixed_style') or item.get('flags',0) & 18 or item.get('alpha',255) != 255:
                    raise ValueError('혼합 서식·굵기·기울임·투명도가 있는 영역입니다. 서식 손상을 막기 위해 일괄 수정을 적용하지 않습니다.')
                text, occurrences = pattern.subn(lambda m: replacement, item['text'])
                bounds = trial._replacement_bounds(number,item,text)
                trial.edit_text(number, item, text, bounds, item['size'])
                count += occurrences
                if progress:progress(index+1,len(hits))
            if cancel and cancel():raise ValueError('사용자가 취소했습니다.')
        except Exception as exc:
            trial.close()
            raise ValueError(f'{number+1}페이지 일괄 수정 실패. 모든 변경을 취소했습니다: {exc}') from exc
        self.undo_stack.append((before, self.dirty))
        self.undo_stack = self.undo_stack[-10:]
        self.redo_stack.clear()
        self.doc.close()
        self.doc, self.dirty = trial.doc, True
        return count

    def edit_image(self, page_number, item=None, filename=None, bounds=None):
        if item:
            xref = item.get('xref', 0)
            occurrences = sum(i.get('xref') == xref for page in self.doc for i in page.get_image_info(xrefs=True))
            if not xref or occurrences != 1:
                raise ValueError('여러 곳에서 공유하거나 인라인으로 저장된 이미지는 개별 교체·삭제할 수 없습니다.')
        def action(doc):
            page = doc[page_number]
            if item:
                if filename:
                    page.replace_image(item['xref'], filename=str(filename))
                else:
                    page.delete_image(item['xref'])
            elif filename:
                page.insert_image(self.rectangle(page, bounds), filename=str(filename), keep_proportion=True)
            else:
                raise ValueError('이미지 파일을 선택해 주세요.')
        self._change(action)

    def save(self, path):
        output = Path(path).resolve()
        if output == self.source or (output.exists() and os.path.samefile(output, self.source)):
            raise ValueError('원본 보호를 위해 다른 파일 이름으로 저장해 주세요.')
        fd, temporary = tempfile.mkstemp(suffix='.pdf', dir=output.parent)
        os.close(fd)
        try:
            self.doc.save(temporary, garbage=4, deflate=True)
            with fitz.open(temporary) as check:
                if len(check) != len(self.doc):
                    raise ValueError('저장한 PDF의 페이지 수가 달라졌습니다.')
                for i in range(len(check)):
                    if (check[i].rect != self.doc[i].rect or check[i].rotation != self.doc[i].rotation):
                        raise ValueError('저장한 PDF의 페이지 구조가 달라졌습니다.')
                    if check[i].get_text() != self.doc[i].get_text():
                        raise ValueError('저장한 PDF의 텍스트가 달라졌습니다. 저장을 취소합니다.')
                    def links(page):
                        return [{k: v for k, v in link.items() if k not in ('xref', 'id')}
                                for link in page.get_links()]
                    if links(check[i]) != links(self.doc[i]):
                        raise ValueError('저장한 PDF의 하이퍼링크가 달라졌습니다. 저장을 취소합니다.')
            os.replace(temporary, output)
            self.dirty = False
            # A saved document becomes the new undo baseline for dirty tracking.
            self.undo_stack.clear(); self.redo_stack.clear()
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def open_pdf_editor(parent):
    from src.pdf_editor_window import PdfEditorWindow
    from src.file_dialogs import ask_open_file
    path = ask_open_file(parent=parent, title='편집할 PDF 선택', filetypes=[('PDF', '*.pdf')])
    if path:
        PdfEditorWindow(parent, path)
