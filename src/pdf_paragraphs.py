"""Reconstruct horizontal reading units while retaining every source glyph."""
import hashlib
from bisect import bisect_right
import re
import statistics
from dataclasses import replace

import fitz

from src.models import ElementType


def _text(el):
    return (el.element_type != ElementType.IMAGE and
            el.metadata.get('writing_mode', 'horizontal') == 'horizontal' and
            not el.metadata.get('review_reasons'))


def split_grammar(left, right):
    """Require a grammatical expression spanning, not merely near, the boundary."""
    left, right = left.rstrip(), right.lstrip()
    if not left or not right or re.match(r'[■●•・◆◇□「『]|\d+[.)．]', right):
        return False
    tail = left[-24:]
    joined = tail + right[:24]
    boundary = len(tail)
    return any(m.start(1) < boundary < m.end(1) for m in re.finditer(
        r'(?=(でき(?:ず|ない|ません|る)|出来(?:ず|ない|ません|る)|'
        r'ことが(?:でき|出来)|なければならない|してはならない|すること|'
        r'[てで]は(?:いけない|いけません|ならない|なりません)|'
        r'場合に限(?:る|り)|場合のみ|に限る|一つのみ|つのみ|使用可能|使用不可))', joined))


def split_bracket(left, right):
    """A short Japanese label opened on the left and closed on the right."""
    left, right = left.rstrip(), right.lstrip()
    if not right or re.match(r'[■●•・◆◇□「『]|\d+[.)．]', right):
        return False
    pairs = {'<':'>', '＜':'＞', '〈':'〉', '《':'》', '【':'】', '(' : ')', '（':'）'}
    stack = []
    for i, char in enumerate(left):
        if char in pairs:
            stack.append((char,i))
        elif char in pairs.values():
            if not stack or pairs[stack[-1][0]] != char:
                stack = []
            else:
                stack.pop()
    if not stack:
        return False
    opening, index = stack[-1]
    if opening in ('<','＜') and re.match(r'\s*\d',left[index+1:]):
        return False  # Likely a numeric inequality, not an inline label.
    ending = right.find(pairs[opening])
    if ending < 0:
        return False
    label = left[index+1:] + right[:ending]
    return (0 < len(label) <= 80 and bool(re.search(r'[ぁ-ヺ一-龥]',label)) and
            not re.search(r'[。！？!?\n<>＜＞〈〉《》【】()]',label))


def _union(rectangles):
    result = fitz.Rect(rectangles[0])
    for rect in rectangles[1:]:
        result |= fitz.Rect(rect)
    return result


def _join(a, b, separator=''):
    meta = dict(a.metadata)
    for key in ('chars', 'spans', 'ruby', 'foreground_rects'):
        meta[key] = [*a.metadata.get(key, []), *b.metadata.get(key, [])]
    meta['member_ids'] = [*a.metadata.get('member_ids', [a.element_id]),
                          *b.metadata.get('member_ids', [b.element_id])]
    meta['layout_members'] = [*a.metadata.get('layout_members', [list(a.bbox)]),
                              *b.metadata.get('layout_members', [list(b.bbox)])]
    meta['joint_paragraph_layout'] = True
    meta['source_bbox'] = list(_union([a.metadata.get('source_bbox', a.bbox),
                                       b.metadata.get('source_bbox', b.bbox)]))
    box = _union([a.bbox, b.bbox])
    meta['layout_bbox'] = list(_union([a.metadata.get('layout_bbox', a.bbox),
                                       b.metadata.get('layout_bbox', b.bbox)]))
    meta['line_regions'] = []
    content = a.content.rstrip() + separator + b.content.lstrip()
    return replace(a, content=content, source_content=content, bbox=tuple(box), metadata=meta)



LIMIT = 1200
LIST = re.compile(r'^\s*(?:[■●•・◆◇□★▼※]|[-*]\s|\d+[.)．](?!\d))')
LABEL = re.compile(r'^\s*[^\s：:。！？、,.!?]{1,10}[：:](?!//|\d{2}[:：])\s*(?=\S)')
VOICE = re.compile(r'^\s*(?:[^「『\n。！？]{0,18}[「『]|[“"])')
END = re.compile(r'(?:[。！？!?]+|(?<!\.)\.(?!\.))[」』”"）)]*(?=\s|$|[^\x00-\x7f])')


def sentence_ends(text):
    for m in END.finditer(text):
        if text[m.start()] == '.' and re.search(
                r'(?i)\b(?:[A-Z]|Mr|Mrs|Dr|Ms|Prof|etc|vs|e\.g|i\.e|St|No)$', text[:m.start()]):
            continue
        yield m.end()


def sentence_parts(text, halve=False):
    length = len(text.rstrip())
    cuts = [i for i in sentence_ends(text) if i < length]
    if halve and cuts:
        cuts = [min(cuts, key=lambda i: abs(i-len(text)/2))]
    start = 0
    parts = []
    for end, following in zip(cuts, cuts[1:]+[len(text)]):
        if halve or following-start > LIMIT:
            parts.append(text[start:end].strip())
            start = end
    return parts + [text[start:].strip()]


def bounded_clauses(text, terms=(), limit=LIMIT):
    """Lossless fallback for a sentence too long for a single model request."""
    if len(text) <= limit:
        return [text]
    token = re.compile(r'TRPGSANCLOCK[A-Z]+END|(?:\d+[dDＤｄ]\d+(?:[+\-]\d+)?|'
                       r'\d+(?:[.,，．]\d+)*)(?:％|%|回|人|点)?|'
                       r'場合に限り|場合は|ならば|なければ|するとき|できない|以上|以下|未満')
    blocked = set()
    for m in token.finditer(text):
        blocked.update(range(m.start()+1,m.end()))
    for term in set(terms):
        if len(term)<2:
            continue
        for m in re.finditer(re.escape(term),text):
            blocked.update(range(m.start()+1,m.end()))
    breaks = [m.end() for m in re.finditer(r'[、，,;；\s]|場合は|ならば|するとき',text)
              if m.end() not in blocked]
    parts = []
    start = 0
    while len(text)-start > limit:
        end = start+limit
        index = bisect_right(breaks,end)
        if index and breaks[index-1] > start and text[start:breaks[index-1]].strip():
            end = breaks[index-1]
        while end>start and end in blocked:
            end -= 1
        if end==start:
            raise ValueError('분리할 수 없는 보호 표기가 번역 요청 상한보다 깁니다.')
        parts.append(text[start:end])
        start = end
    return parts+[text[start:]]


def _mark_boundaries(column, bounds, images):
    """Only classify short isolated margin runs, adjacent captions and repeated fields."""
    def mark(e, role, reason):
        e.metadata.update(role=role, paragraph_boundary_reason=reason, _nonbody=True)

    def field(e):
        match = LABEL.match(e.content)
        return match and re.fullmatch(r'[^。！？!?：:\n]{1,16}',e.content[match.end():])

    for i,e in enumerate(column):
        size = e.metadata['fontsize']
        box = fitz.Rect(e.bbox)
        if i and field(e) and field(column[i-1]):
            prev = column[i-1]
            if (abs(prev.bbox[0]-box.x0)<=.5*size and 0<=box.y0-prev.bbox[3]<=2*size
                    and prev.metadata['fontsize']==size):
                for row in (prev,e):
                    mark(row,'field','repeated_label_value')
        if e.metadata.get('_nonbody') and e.metadata.get('role') not in ('content',None):
            continue
        if box.height>1.8*size or len(e.content.strip())>24:
            continue
        if any(0<=box.y0-r.y1<=1.25*size and
               min(r.x1,box.x1)-max(r.x0,box.x0)>=box.width*.7 and
               box.width<=r.width+size for r in images):
            mark(e,'caption','short_text_below_image')
            continue
        top = box.y0 <= bounds.y0+min(bounds.height*.09,4*size)
        bottom = box.y1 >= bounds.y1-min(bounds.height*.09,4*size)
        if not (top or bottom):
            continue
        if re.fullmatch(r'\s*[-–—]?\s*\d+(?:\s*/\s*\d+)?\s*[-–—]?\s*',e.content):
            mark(e,'page_number','margin_page_number')
            continue
        # A normal body run near the page edge is not a running heading.
        if (box.width>12*size or LIST.match(e.content) or VOICE.match(e.content) or LABEL.match(e.content)
                or (len(column)>1 and not any(t.bbox[2]-t.bbox[0]>=box.width*1.4 for t in column))):
            continue
        if top and i==0 and (len(column)==1 or column[1].bbox[1]-box.y1>=.55*size):
            mark(e,'header','isolated_top_margin')
        elif bottom and i==len(column)-1 and (not i or box.y0-column[i-1].bbox[3]>=.55*size):
            mark(e,'footer','isolated_bottom_margin')


def _connect(a, b):
    left, right = a.content.rstrip(), b.content.lstrip()
    if re.search('[a-z]{3,}-$', left) and re.match('[a-z]', right):
        if not re.search(r'\b(?:well|self|non|long|short|half|full|high|low)-$', left):
            a = replace(a, content=left[:-1])
        return _join(a, b)
    return _join(a, b, '' if re.search('[ぁ-ヺ一-龥。！？、]', left[-20:] + right[:20]) else ' ')


def _chunks(lines, target):
    start = 0
    length = 0
    cut = 0
    for i, line in enumerate(lines):
        if target == 'ko' and length + len(line.content) > LIMIT and cut > start:
            yield lines[start:cut]
            start = cut
            length = sum(len(e.content)+1 for e in lines[start:i])
        length += len(line.content)+1
        if any(p == len(line.content.rstrip()) for p in sentence_ends(line.content.rstrip())):
            cut = i+1
    yield lines[start:]


def reconstruct_paragraphs(elements, page, source='auto', target='ko', cancel=lambda: None):
    from src.language_policy import protected_lines
    offset = elements[0].index if elements else 0
    # PyMuPDF can return the two columns of each baseline as one block.
    # Require repeated sentence-length runs and a clear, unruled gutter.
    from collections import Counter
    gutters = {}
    rules = [d['rect'] for d in page.get_drawings()]
    for el in elements:
        lines = el.metadata.get('line_regions', [])
        if not _text(el) or len(lines)!=2 or el.metadata.get('separate_cell'):
            continue
        a,b = sorted(lines,key=lambda l:l['bbox'][0])
        size = el.metadata['fontsize']
        if (abs(a['bbox'][1]-b['bbox'][1])<2 and b['bbox'][0]-a['bbox'][2]>=2*size
                and all(l['bbox'][2]-l['bbox'][0]>=12*size and
                        re.search('[。！？.!?]$',l['text'].strip()) for l in lines)
                and not any(r.x0 < b['bbox'][0] and r.x1 > a['bbox'][2] and
                            r.y0 <= a['bbox'][3]+size and r.y1 >= a['bbox'][1]-size for r in rules)):
            gutters[el.element_id]=(round(a['bbox'][0]),round(b['bbox'][0]))
    counts = Counter(gutters.values())
    prepared = []
    for el in elements:
        lines = el.metadata.get('line_regions', [])
        shared_row = _text(el) and any(abs(a['bbox'][1] - b['bbox'][1]) < 2
            for i, a in enumerate(lines) for b in lines[i + 1:])
        styles = {(round(s['size'], 1), s['flags'], s['color'])
                  for line in lines for s in line['spans'] if s['text'].strip()}
        aligned = bool(lines) and (max(l['bbox'][0] for l in lines) - min(l['bbox'][0] for l in lines)
                                   <= el.metadata.get('fontsize', 0) * 1.2)
        if _text(el) and len(lines) > 1 and (shared_row or (len(styles) == 1 and aligned)):
            for i, line in enumerate(lines):
                if not line['text'].strip():
                    continue
                main = max(line['spans'], key=lambda s: len(s['text']))
                # Splitting a paragraph must not discard a foreground avoidance inset.
                layout = fitz.Rect(line['bbox']) & fitz.Rect(el.metadata.get('layout_bbox', el.bbox))
                if layout.is_empty:
                    layout = fitz.Rect(line['bbox'])
                line = {**line, 'layout_bbox': list(layout)}
                prepared.append(replace(el, content=line['text'], source_content=line['text'],
                    bbox=tuple(line['bbox']), element_id=el.element_id + f'_piece_{i}',
                    metadata={**el.metadata, 'source_bbox': list(line['bbox']),
                        'separate_cell': el.metadata.get('separate_cell') or
                            (shared_row and counts[gutters.get(el.element_id)]<4), 'paragraph_start': line.get('paragraph_start', False),
                        'layout_bbox': list(layout), 'line_regions': [line],
                        'chars': line['chars'], 'spans': line['spans'], 'fontsize': main['size'],
                        'color': main['color'], 'flags': main['flags']}))
        else:
            prepared.append(replace(el, metadata=dict(el.metadata)))
    elements = prepared
    for el in elements:
        lines = el.metadata.get('line_regions', [])
        if lines:
            el.metadata.setdefault('paragraph_start', lines[0].get('paragraph_start', False))
        if _text(el) and protected_lines(el.content, source, target):
            el.metadata['protected_lines'] = True
    removed = set()
    # Small kana directly above a larger overlapping base are pronunciation, not
    # independent prose. Ambiguous candidates stay independent for review.
    for ruby in elements:
        cancel()
        if not _text(ruby) or not re.fullmatch(r'[ぁ-ゖァ-ヺー\s]+', ruby.content):
            continue
        r = fitz.Rect(ruby.bbox)
        candidates = []
        for base in elements:
            if base is ruby or not _text(base):
                continue
            b = fitz.Rect(base.bbox)
            size = base.metadata['fontsize']
            if (ruby.metadata['fontsize'] <= size * .65 and r.y0 < b.y0 and
                r.y1 <= b.y0 + b.height * .55 and b.y0 - r.y1 <= size * .3 and
                min(r.x1, b.x1) - max(r.x0, b.x0) >= r.width * .25):
                candidates.append(base)
        if candidates and max(b.bbox[1] for b in candidates) - min(b.bbox[1] for b in candidates) < 1:
            base = max(candidates, key=lambda b: min(r.x1, b.bbox[2]) - max(r.x0, b.bbox[0]))
            meta = dict(base.metadata)
            covered = sorted([c for b in candidates for c in b.metadata['chars']
                              if r.x0 <= (c['bbox'][0] + c['bbox'][2]) / 2 <= r.x1],
                             key=lambda c: c['bbox'][0])
            ruby_base = ''.join(c['c'] for c in covered) or base.content
            meta['chars'] = [*meta['chars'], *ruby.metadata['chars']]
            meta['ruby'] = [*meta.get('ruby', []), {'reading': ruby.content,
                'base': ruby_base, 'bbox': list(r), 'id': ruby.element_id}]
            meta['source_bbox'] = list(_union([meta.get('source_bbox', base.bbox), r]))
            meta['member_ids'] = [*meta.get('member_ids', [base.element_id]), ruby.element_id]
            base.metadata = meta
            removed.add(ruby.element_id)
    remaining = [e for e in elements if e.element_id not in removed]
    illustrations = [fitz.Rect(e.bbox) for e in elements
                     if e.element_type == ElementType.IMAGE and e.bbox]
    # Some PDFs paint one contiguous highlight rectangle per text line.
    # Treat touching identical fills as one background, while keeping rules
    # below as barriers (a table separator must still prevent joining).
    panel_groups = []
    for d in sorted(page.get_drawings(), key=lambda d: (d['rect'].x0, d['rect'].y0)):
        if d.get('fill') is None or d.get('fill_opacity', 1) != 1:
            continue
        r = fitz.Rect(d['rect'])
        for old, fill in panel_groups:
            if (fill == d['fill'] and abs(old.x0-r.x0)<.1 and abs(old.x1-r.x1)<.1
                    and 0 <= r.y0-old.y1 <= .1):
                old.include_rect(r)
                break
        else:
            panel_groups.append((r, d['fill']))
    panels = [r for r, _ in panel_groups]
    drawings = [fitz.Rect(d['rect']) for d in page.get_drawings()]
    panels.extend(r for r in drawings if r.width > 4 and r.height > 4)
    annotations = [a.rect for a in page.annots() or []] + [w.rect for w in page.widgets() or []]
    links = [fitz.Rect(link['from']) * page.derotation_matrix for link in page.get_links()]
    def avoids_artwork(a, b):
        union = _union([a.bbox, b.bbox])
        if a.page_num != b.page_num or any(e.metadata.get('protected_lines') or
                e.metadata.get('separate_cell') or e.element_type not in (ElementType.TEXT, ElementType.LIST_ITEM)
                for e in (a,b)):
            return False
        if any(union.intersects(r) for r in annotations):
            return False
        if any(union.intersects(r) and not (fitz.Rect(a.bbox).intersects(r) or
                fitz.Rect(b.bbox).intersects(r)) for r in links):
            return False
        if any(union.intersects(fitz.Rect(r)) for e in (a,b) for r in e.metadata.get('foreground_rects', [])):
            return False
        if any(r.height>1 and r.intersects(union) and not r.contains(union) and
               not (fitz.Rect(a.bbox).intersects(r) or fitz.Rect(b.bbox).intersects(r)) for r in panels):
            return False
        if sum(r.intersects(union) for r in links) > 1:
            return False
        if any(r.contains(fitz.Rect(a.bbox)) != r.contains(fitz.Rect(b.bbox)) for r in panels):
            return False
        # Full enclosing backgrounds/panels already sit behind both source lines.
        # A portrait in the notch of wrapped text must never enter the union.
        if any(r.intersects(union) and not r.contains(union) for r in illustrations):
            return False
        members = set(a.metadata.get('member_ids', [a.element_id])) | set(b.metadata.get('member_ids', [b.element_id]))
        for other in elements:
            if other.element_id in members or other is a or other is b or not other.bbox:
                continue
            if other.bbox[1] >= union.y1 or other.bbox[3] <= union.y0:
                continue
            r = fitz.Rect(other.bbox)
            if r.intersects(union) and not fitz.Rect(a.bbox).intersects(r) and not fitz.Rect(b.bbox).intersects(r):
                return False
        return True
    def compatible(a, b):
        return (_text(a) and _text(b) and
            abs(a.metadata['fontsize'] - b.metadata['fontsize']) <= .15 and
            a.metadata.get('color') == b.metadata.get('color') and
            {s.get('alpha', 255) for s in a.metadata.get('spans', []) if s.get('text', '').strip()} ==
            {s.get('alpha', 255) for s in b.metadata.get('spans', []) if s.get('text', '').strip()} and
            a.metadata.get('flags') == b.metadata.get('flags'))
    def single_line(e):
        lines = e.metadata.get('line_regions', [])
        return len(lines) <= 1 and '\n' not in e.content
    # Same-baseline fragments caused by ruby and split font runs. Large gaps are
    # table columns, and must never be interpreted as a single phrase.
    rows = []
    for el in remaining:
        if rows:
            a = rows[-1]
            size = a.metadata.get('fontsize', 0)
            if (compatible(a, el) and single_line(a) and single_line(el) and
                avoids_artwork(a, el) and abs(a.bbox[3] - el.bbox[3]) < 1 and -size <= el.bbox[0] - a.bbox[2] <= .65 * size):
                rows[-1] = _join(a, el)
                continue
        rows.append(el)
    positions = {e.element_id:i for i,e in enumerate(rows)}
    columns = []
    body = statistics.median([e.metadata['fontsize'] for e in rows if _text(e)] or [10])
    by_position = {}
    for e in sorted(rows, key=lambda e: e.bbox[0]):
        cancel()
        size = e.metadata.get('fontsize', body)
        x, y, right, bottom = e.bbox
        if not _text(e):
            columns.append([e])
            continue
        # Cluster left edges without chaining a staircase across the gutter.
        column = next((c for c in reversed(columns) if _text(c[0]) and
                       x-c[0].bbox[0] <= size*1.6 and x < c[0].bbox[2]), None)
        # The hanging tail of a wide dialogue can start under its opening quote.
        previous = rows[positions[e.element_id]-1] if positions[e.element_id] else None
        if (previous and previous.element_id in by_position and
                previous.bbox[2]-previous.bbox[0]>=size*24 and
                previous.bbox[0]<=x<=previous.bbox[0]+size*6 and right<=previous.bbox[2]+size and
                -.3*size<=y-previous.bbox[3]<=size and
                re.search('[「『]',previous.content) and re.search('[」』]$',e.content)):
            column = by_position[previous.element_id]
            e.metadata['_dialogue_tail'] = True
        if column is None:
            column = [e]
            columns.append(column)
        else:
            column.append(e)
        by_position[e.element_id] = column
        if (re.fullmatch(r'\s*(?:《[^》]{1,32}》|【[^】]{1,32}】|[■●・◆]\S{1,4})\s*',e.content)
                or re.search(r'(?i)\b(?:copyright|all rights reserved|licensed|licensing)\b|©',e.content)
                or e.metadata.get('role') in ('header','footer','caption','title','label') or
                e.metadata.get('protected_lines') or e.metadata.get('separate_cell') or
                size > body*1.25 or e.content.strip().isdigit() or
                re.match(r'^(?:図|表|Fig\.?|Table)\s*\d|^(?:STR|CON|DEX|INT|POW|HP|MP)\s*[:：]?\s*\d',e.content,re.I)
                or (not e.metadata.get('ruby') and right-x < size*6 and not re.search(r'[。！？.!?」』]$',e.content.strip())
                    and not LIST.match(e.content) and not VOICE.match(e.content) and not LABEL.match(e.content))):
            e.metadata['_nonbody'] = True
    spacing = []
    samples = {}
    for idx,c in enumerate(columns):
        c.sort(key=lambda e:e.bbox[1])
        if not _text(c[0]):
            continue
        _mark_boundaries(c, page.rect * page.derotation_matrix, illustrations)
        boundary = min(e.bbox[0] for e in c)
        for i,e in enumerate(c):
            m, size = e.metadata, e.metadata['fontsize']
            if len(c)>1:
                m['column_id'] = f'{e.page_num}:{idx}'
                m['_column_left'] = boundary
            if (not m.get('_dialogue_tail') and i+1<len(c) and e.bbox[0]-boundary>=.8*size and
                    abs(c[i+1].bbox[0]-boundary)<.4*size and
                    (not i or (not LIST.match(c[i-1].content) and
                               abs(e.bbox[0]-c[i-1].bbox[0])>=.4*size))):
                m['paragraph_start'] = True
                m['_coordinate_indent'] = True
            panel = tuple(k for k,r in enumerate(panels) if r.contains(fitz.Rect(e.bbox)))
            m['_flow'] = (idx, round(size,1), m.get('flags'),m.get('color'),panel,
                          tuple(sorted({s.get('alpha',255) for s in m.get('spans',[]) if s.get('text','').strip()})))
            m['prose_layout'] = not (m.get('_nonbody') or LIST.match(e.content) or VOICE.match(e.content) or LABEL.match(e.content))
        for a,b in zip(c,c[1:]):
            size = a.metadata['fontsize']
            gap = b.bbox[1]-a.bbox[3]
            if (a.metadata['_flow']==b.metadata['_flow'] and -.3*size<=gap<=2*size
                    and not any(e.metadata.get('_nonbody') for e in (a,b))):
                spacing.append((a.bbox[0],size,a.metadata.get('flags'),a.metadata.get('color'),gap))
                samples.setdefault(a.metadata['_flow'],[]).append((gap,b.bbox[1]-a.bbox[1]))
        widths = {}
        for e in c:
            key = e.metadata['_flow']
            widths[key] = max(widths.get(key,0),e.bbox[2]-boundary)
        for e in c:
            e.metadata['_width'] = widths[e.metadata['_flow']]
    learned = {k:(statistics.median(g),statistics.median(p)) for k,v in samples.items()
               if len(v)>=3 for g,p in [zip(*v)]}
    rows = [e for c in columns for e in c]

    def continued_wide_line(a, b, end, gap, size):
        if b.metadata.get('paragraph_start') or re.match(r'^\s*[■●•]', b.content):
            return False
        if re.search(r'[。！？.!?：:][」』”"）)]*$', a.content.rstrip()):
            return False
        samples = [v[4] for v in spacing if abs(v[0] - end[0]) <= size * .5
                   and abs(v[1] - size) <= .15 and v[2] == a.metadata.get('flags')
                   and v[3] == a.metadata.get('color') and abs(v[4] - gap) <= size * .15]
        if end[2] - end[0] >= size * 18 and len(samples) >= 3 and abs(gap - statistics.median(samples)) <= size * .15:
            return True
        # Additional allowance only for unfinished Japanese prose, never a
        # heading/stat line or a new dialogue/list. Keep legacy grouping stable.
        if (end[2] - end[0] < size * 6 or not re.search(r'[ぁ-ヺ一-龥]$', a.content.rstrip())
                or re.search(r'\b(?:STR|CON|DEX|HP|MP)\s*\d', a.content)
                or re.match(r'^\s*[■●•・◆◇★▼＞>]|^\s*[^「『\n]{1,20}[「『]', b.content)):
            return False
        samples = [v[4] for v in spacing if abs(v[0] - end[0]) <= size * 1.2
                   and abs(v[1] - size) <= .15 and v[2] == a.metadata.get('flags')
                   and v[3] == a.metadata.get('color') and abs(v[4] - gap) <= size * .15]
        return len(samples) >= 3 and abs(gap - statistics.median(samples)) <= size * .15

    groups = []
    result = []
    for el in rows:
        cancel()
        if result and _text(el) and _text(result[-1]) and el.metadata.get('column_id') and (
                el.metadata['column_id']==result[-1].metadata.get('column_id')):
            a = result[-1]
            size = a.metadata.get('fontsize', 0)
            end = a.metadata.get('last_line_bbox', a.bbox)
            gap = el.bbox[1] - end[3]
            between = fitz.Rect(min(end[0], el.bbox[0]), end[3], max(end[2], el.bbox[2]), el.bbox[1])
            blocked = any(r.y0 >= end[3] and r.y1 <= el.bbox[1] and
                          r.x0 < between.x1 and r.x1 > between.x0 for r in drawings)
            # A rule closely following the ink width is an underline only when
            # both lines have matching decoration and the sentence is unfinished.
            def underline_parts(rect, element):
                glyphs = [c['bbox'] for c in element.metadata.get('chars', [])
                          if abs(c['bbox'][3]-rect[3]) <= size*.2]
                starts = [rect[0], *[c[0] for c in glyphs]]
                ends = [rect[2], *[c[2] for c in glyphs]]
                return [r for r in drawings if r.height <= 1 and r.width >= size and
                    r.x0 >= rect[0]-1 and r.x1 <= rect[2]+1 and
                    min(abs(r.x0-x) for x in starts) <= 1.5 and
                    min(abs(r.x1-x) for x in ends) <= 1.5 and
                    -size*.1 <= r.y0-rect[3] <= size*.35]
            left_underlines = underline_parts(end,a)
            right_underlines = underline_parts(el.bbox,el)
            def underlined(parts,rect):
                return sum(r.width for r in parts) >= (rect[2]-rect[0])*.35
            underline_continuation = (compatible(a, el) and size > 0 and
                underlined(left_underlines,end) and underlined(right_underlines,el.bbox) and
                not re.search(r'[。！？.!?：:][」』”"）)]*$', a.content.rstrip()) and
                not re.match(r'^\s*[■●•・◆◇□「『]',el.content) and
                not el.metadata.get('paragraph_start') and
                abs(el.bbox[0]-end[0]) <= size*1.2 and
                end[2]-end[0] >= size*6 and -.3*size <= gap <= size)
            if underline_continuation:
                blocked = any(r.y0 >= end[3] and r.y1 <= el.bbox[1] and
                    r.x0 < between.x1 and r.x1 > between.x0 and r not in left_underlines for r in drawings)
            # Wrapped dialogue may have generous leading and a very short final
            # line. Require an open quote and matching geometry, not length alone.
            quote_continuation = (compatible(a, el) and size > 0 and
                (any(a.content.count(op) > a.content.count(cl) for op, cl in [('「', '」'), ('『', '』')]) or
                 (re.fullmatch(r'[ぁ-ゖ]{1,5}[！!？?。]?[」』]', el.content.strip()) and
                  re.search(r'[ぁ-ゖ一-龥]$', a.content.rstrip()))) and
                not el.metadata.get('paragraph_start') and
                not re.match(r'^\s*[「『■●•・◆◇]', el.content) and
                abs(el.bbox[0] - end[0]) <= size * 1.2 and
                end[2] - end[0] >= size * 6 and
                el.bbox[2] <= end[2] + size and -.3 * size <= gap <= size)
            grammar_continuation = (compatible(a, el) and size > 0 and
                (split_grammar(a.content, el.content) or split_bracket(a.content, el.content)) and
                not el.metadata.get('paragraph_start') and
                end[2]-end[0] >= size*6 and abs(el.bbox[0]-end[0]) <= size*1.2 and
                el.bbox[2] <= end[2]+size and -.3*size <= gap <= size)
            if grammar_continuation and underlined(left_underlines,end):
                blocked = any(r.y0 >= end[3] and r.y1 <= el.bbox[1] and
                    r.x0 < between.x1 and r.x1 > between.x0 and r not in left_underlines for r in drawings)
            # A wrapped sentence can end with a short indented suffix, or switch
            # bold off after an emphasized term. Require an unfinished long line
            # in the same column; preserve all original glyph/style metadata.
            wrapped = (_text(a) and _text(el) and size > 0 and
                abs(size - el.metadata.get('fontsize', 0)) <= .15 and
                a.metadata.get('color') == el.metadata.get('color') and
                (a.metadata.get('flags', 0) ^ el.metadata.get('flags', 0)) & ~16 == 0 and
                end[2] - end[0] >= size * 24 and
                not re.search(r'[。！？.!?：:][」』”"）)]*$', a.content.rstrip()) and
                not a.content.rstrip().endswith(('」', '』', '”', '"')) and
                bool(re.search(r'[ぁ-ヺ一-龥]', el.content)) and
                not re.match(r'^\s*[■●•・◇〇※]|^\s*[QA][「『:：]', el.content) and
                not el.metadata.get('paragraph_start') and
                -size * 1.2 <= el.bbox[0] - end[0] <= size * 6 and
                el.bbox[2] <= end[2] + size and -.3 * size <= gap <= size)
            if wrapped and blocked:
                # Short underlines beneath a speaker/name are text decoration,
                # not a separator spanning the paragraph or the next line.
                barriers = [r for r in drawings if r.y0 >= end[3] and r.y1 <= el.bbox[1]
                            and r.x0 < between.x1 and r.x1 > between.x0]
                blocked = any(not (r.height <= 1 and r.width < (end[2]-end[0])*.25
                    and r.y0-end[3] <= size*.25 and any(
                        abs(r.x0-s['bbox'][0]) < 1 and abs(r.x1-s['bbox'][2]) < 1
                        for s in a.metadata.get('spans', []))) for r in barriers)
            prev = groups[-1][-1]
            done = bool(re.search(r'[。！？.!?][」』”"）)]*$', prev.content.rstrip()))
            style = prev.metadata['_flow']
            normal = learned.get(style)
            fill = (end[2]-end[0])/max(.01,prev.metadata['_width'])
            aligned = abs(el.bbox[0]-end[0]) <= size*1.2
            regular = (abs(gap-normal[0]) <= .25*size and
                       abs(el.bbox[1]-end[1]-normal[1]) <= .35*size if normal else
                       gap <= .8*size+.001 and fill >= .8 and abs(el.bbox[0]-end[0]) <= size*.5)
            ruby_tail = (prev.metadata.get('ruby') and not done and aligned and gap<=.55*size and
                         re.match(r'^[ぁ-ヺ一-龥]+$', el.content) and el.metadata.get('role') not in
                         ('title','header','footer','label','caption'))
            special = wrapped or quote_continuation or underline_continuation or grammar_continuation or ruby_tail
            hard_break = (el.metadata.get('paragraph_start')
                or prev.metadata.get('_nonbody')
                or (el.metadata.get('_nonbody') and not ruby_tail) or LIST.match(el.content)
                or VOICE.match(el.content) or LABEL.match(el.content) or blocked or gap < -.3*size
                or (normal and gap >= normal[0]+max(.45*size,.5*normal[0]))
                or prev.metadata['_flow'][4:] != el.metadata['_flow'][4:])
            hanging = LIST.match(a.content) and 0 <= el.bbox[0]-end[0] <= size*1.6
            opened = any(a.content.count(op)>a.content.count(cl) for op,cl in [('「','」'),('『','』')])
            item = bool(LIST.match(a.content) or LABEL.match(a.content))
            if LABEL.match(a.content) and not done and not opened and len(a.content.strip())<=10:
                a.metadata.setdefault('paragraph_boundary_reason','ambiguous_short_label')
                hard_break = True
            continuation = ((opened or item) and (aligned or hanging) and
                            (gap<=size or (normal and regular)) and style==el.metadata['_flow'])
            if continuation:
                allow = True
            elif done:
                allow = (regular and fill >= .6 and a.metadata['prose_layout'] and
                         el.metadata['prose_layout'] and not prev.metadata.get('_nonbody')
                         and len(prev.content.strip()) >= 6 and style==el.metadata['_flow']
                         and not (len(prev.content.strip())*size < (end[2]-end[0])*.45))
            else:
                allow = special or (not prev.metadata.get('_nonbody') and
                    (gap<=.55*size or regular or continued_wide_line(a,el,end,gap,size)))
            if not special and not opened and prev.content.rstrip().endswith((')', '）', '】', '》', '」', '』')):
                allow = False
            if (not hard_break and allow and (compatible(a,el) or wrapped)
                    and single_line(el) and not a.metadata.get('line_regions')
                    and (aligned or wrapped or hanging) and avoids_artwork(a,el)):
                merged = _connect(a,el)
                merged.metadata['last_line_bbox'] = list(el.bbox)
                result[-1] = merged
                groups[-1].append(el)
                continue
        if _text(el) and single_line(el):
            el.metadata['line_regions'] = []
        result.append(el)
        groups.append([el])
    output = []
    for group in sorted(groups,key=lambda g:positions[g[0].element_id]):
        cancel()
        first = group[0]
        if not _text(first):
            output.append(first)
            continue
        identity = [(e.element_id,e.content) for e in group]
        gid = first.element_id+'_'+hashlib.sha256(repr(identity).encode()).hexdigest()[:16]
        chunks = list(_chunks(group,target))
        for i,chunk in enumerate(chunks):
            el = chunk[0]
            for part in chunk[1:]:
                el = _connect(el,part)
            m = el.metadata
            if m.get('member_ids'):
                el.element_id += '_paragraph_' + hashlib.sha256(el.content.encode()).hexdigest()[:10]
            if first.metadata.get('prose_layout') or len(group)>1:
                lines = [line for part in chunk for line in part.content.splitlines()]
                reason = ('list_continuation' if LIST.match(first.content) else
                          'dialogue_continuation' if VOICE.match(first.content) else
                          'label_continuation' if LABEL.match(first.content) else
                          'learned_line_spacing' if len(group)>1 and m['_flow'] in learned else
                          'wrapped_sentence' if len(group)>1 else 'source_block')
                m.setdefault('member_ids',[el.element_id])
                m['ruby_count'] = len(m.get('ruby',[]))
                m.setdefault('layout_members',[list(el.bbox)])
                m.update(paragraph_group_id=gid, paragraph_chunk_index=i, paragraph_chunk_count=len(chunks),
                         source_lines=lines,source_line_count=len(lines),column_id=m.get('column_id'),
                         paragraph_grouping_reason=reason, joint_paragraph_layout=len(lines)>1,
                         prose_layout=bool(first.metadata['prose_layout'] or
                            (len(group)>1 and reason in ('list_continuation','dialogue_continuation','label_continuation'))))
                if reason=='list_continuation' and len(group)>1:
                    indent = group[1].bbox[0]-first.bbox[0]
                    if 0 < indent <= 1.6*m['fontsize']:
                        m['hanging_indent'] = indent
            output.append(el)
    for i,e in enumerate(output):
        e.index = offset+i
    return output
