"""Reconstruct horizontal reading units while retaining every source glyph."""
import hashlib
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


def reconstruct_paragraphs(elements, page):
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
                        'separate_cell': shared_row, 'paragraph_start': line.get('paragraph_start', False),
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
    removed = set()
    # Small kana directly above a larger overlapping base are pronunciation, not
    # independent prose. Ambiguous candidates stay independent for review.
    for ruby in elements:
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
    links = [fitz.Rect(link['from']) * page.derotation_matrix for link in page.get_links()]
    def avoids_artwork(a, b):
        union = _union([a.bbox, b.bbox])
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
            if other.element_id in members or other is a or other is b or not _text(other):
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
    # Do not cross a drawn rule or a panel boundary between consecutive lines.
    drawings = [fitz.Rect(d['rect']) for d in page.get_drawings()]
    # Learn repeated line spacing per aligned text column/style. Wide leading
    # alone is not enough: use this allowance only for an unfinished long line.
    spacing = []
    for a, b in zip(rows, rows[1:]):
        size = a.metadata.get('fontsize', 0)
        if (size > 0 and compatible(a, b) and single_line(a) and single_line(b)
                and abs(a.bbox[0] - b.bbox[0]) <= size * .5
                and not a.metadata.get('separate_cell') and not b.metadata.get('separate_cell')):
            gap = b.bbox[1] - a.bbox[3]
            if .55 * size < gap <= 2 * size:
                spacing.append((a.bbox[0], size, a.metadata.get('flags'), a.metadata.get('color'), gap))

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

    result = []
    for el in rows:
        if result:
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
            if ((compatible(a, el) or wrapped) and single_line(el) and avoids_artwork(a, el) and
                not a.metadata.get('separate_cell') and not el.metadata.get('separate_cell') and
                not a.metadata.get('line_regions') and
                (-.3 * size <= gap <= .55 * size or
                 continued_wide_line(a, el, end, gap, size) or wrapped or quote_continuation or underline_continuation or grammar_continuation) and el.bbox[1] > end[1] and
                (wrapped or abs(el.bbox[0] - end[0]) <= size * 1.2 or
                 (re.match(r'^\s*[■●•]', a.content) and
                  not re.match(r'^\s*[■●•]', el.content) and
                  0 <= el.bbox[0] - end[0] <= size * 1.6)) and
                not re.match(r'^\s*[■●•]', el.content) and not blocked):
                separator = '' if re.search(r'[\u3040-\u30ff\u3400-\u9fff]$', a.content) and re.match(
                    r'[\u3040-\u30ff\u3400-\u9fff]', el.content) else ' '
                if el.metadata.get('paragraph_start') or re.match(
                        r'^(?:[^：:\n]{1,20}[：:])', el.content):
                    separator = '\n\n'
                merged = _join(a, el, separator)
                merged.metadata['last_line_bbox'] = list(el.bbox)
                result[-1] = merged
                continue
        if _text(el) and single_line(el):
            el.metadata['line_regions'] = []
        result.append(el)
    for el in result:
        if el.metadata.get('member_ids'):
            signature = hashlib.sha256(el.content.encode()).hexdigest()[:10]
            el.element_id += '_paragraph_' + signature
    return result
