"""Upright top-to-bottom, right-to-left CJK text without rotating the paragraph."""
from dataclasses import replace

import fitz


def merge_vertical_columns(elements):
    pending = [e for e in elements if e.metadata.get('writing_mode') == 'vertical-rl']
    groups = []
    while pending:
        group = [pending.pop(0)]
        changed = True
        while changed:
            changed = False
            for candidate in pending[:]:
                if any(abs(candidate.bbox[1] - e.bbox[1]) <= 3 and
                       abs(candidate.bbox[0] - e.bbox[0]) <=
                       2.5 * max(candidate.metadata['fontsize'], e.metadata['fontsize'])
                       for e in group):
                    group.append(candidate)
                    pending.remove(candidate)
                    changed = True
        groups.append(sorted(group, key=lambda e: -e.bbox[0]))
    replacements, removed = {}, set()
    for group in groups:
        first = min(group, key=lambda e: e.index)
        rect = fitz.Rect(group[0].bbox)
        source_rect = fitz.Rect(group[0].metadata.get('source_bbox', group[0].bbox))
        text = ''
        for el in group:
            rect |= fitz.Rect(el.bbox)
            source_rect |= fitz.Rect(el.metadata.get('source_bbox', el.bbox))
            column = el.metadata['vertical_source']
            if column.startswith('\u3000') and text:
                text += '\n'
            text += column.strip()
        ids = {e.element_id for e in group}
        # Never merge through unrelated text (for example marginal annotations).
        if any(e.element_id not in ids and e.metadata.get('role') != 'image' and
               e.bbox and source_rect.intersects(fitz.Rect(e.bbox)) for e in elements):
            for el in group:
                el.metadata['review_reasons'].append('세로쓰기 열 사이에 다른 텍스트가 있어 문단 결합을 검토해야 합니다.')
            continue
        metadata = dict(first.metadata)
        for key in ('chars', 'spans', 'review_reasons'):
            metadata[key] = [v for e in group for v in e.metadata.get(key, [])]
        metadata['line_regions'] = []
        metadata['column_ids'] = [e.element_id for e in group]
        metadata['source_bbox'] = list(source_rect)
        metadata['layout_bbox'] = list(rect)
        replacements[first.element_id] = replace(first, content=text, source_content=text,
            bbox=tuple(rect), metadata=metadata, element_id=first.element_id + '_vertical')
        removed.update(ids - {first.element_id})
    return [replacements.get(e.element_id, e) for e in elements if e.element_id not in removed]


VERTICAL_FORMS = str.maketrans({'(': '︵', ')': '︶', '[': '﹇', ']': '﹈',
                              '「': '﹁', '」': '﹂', '『': '﹃', '』': '﹄',
                              '（': '︵', '）': '︶', '…': '︙'})


def panel_expansion_candidates(rect, page, size, obstacles):
    """Extend inside a panel only across visually quiet, unobstructed space."""
    rect = fitz.Rect(rect)
    bounds = page.rect * page.derotation_matrix
    obstacles = [fitz.Rect(b) for b in obstacles]
    obstacles.extend(fitz.Rect(a.rect) for a in page.annots() or [])
    obstacles.extend(fitz.Rect(w.rect) for w in page.widgets() or [])
    obstacles.extend(fitz.Rect(link['from']) * page.derotation_matrix for link in page.get_links())
    images = [fitz.Rect(i['bbox']) for i in page.get_image_info()]
    panels = [b for b in images if b.contains(rect) and b.get_area() < page.rect.get_area() * .5]
    for drawing in page.get_drawings():
        box = fitz.Rect(drawing['rect'])
        enclosing = box.contains(rect)
        if enclosing and drawing.get('fill') is not None and drawing.get('fill_opacity', 1) == 1:
            if box.get_area() < bounds.get_area() * .5:
                panels.append(box)
        elif not enclosing:
            # Inflate zero-width rules, so vertical/horizontal lines cannot be crossed.
            pad = max(.5, (drawing.get('width') or 1) / 2)
            obstacles.append(box + (-pad, -pad, pad, pad))
        elif drawing.get('color') is not None and box.get_area() < bounds.get_area() * .5:
            # Keep enclosing vector borders as boundaries as well.
            panels.append(box)
    if not panels:
        return
    panel = min(panels, key=lambda b: b.get_area())
    left = max(panel.x0 + max(7., size), rect.x0 - min(15., size * 2))
    for delta in range(1, 16):
        candidate = fitz.Rect(max(left, rect.x0 - delta), rect.y0, rect.x1, rect.y1)
        if candidate.x0 >= rect.x0:
            break
        added = fitz.Rect(candidate.x0, rect.y0, rect.x0, rect.y1)
        if not bounds.contains(candidate):
            break
        if any(added.intersects(fitz.Rect(b)) for b in obstacles):
            break
        if any(added.intersects(b) for b in images if not b.contains(rect)):
            break
        # A containing raster may be a map or portrait, not decorative paper.
        # Reject contrasted marks in the proposed margin instead of assuming its role.
        preview = page.get_pixmap(matrix=fitz.Matrix(2, 2),
            clip=added * page.rotation_matrix, colorspace=fitz.csGRAY, alpha=False)
        pixels = preview.samples
        if not pixels or max(pixels) - min(pixels) > 80:
            break
        yield candidate
        if candidate.x0 == left:
            break


def vertical_plan(text, rect, font, size, min_size):
    """Return glyph positions; no truncation, and no expansion beyond the panel."""
    rect = fitz.Rect(rect)
    for step in range(101):
        current = size - (size - min_size) * step / 100
        height = current * (font.ascender - font.descender)
        pitch = max(current * 1.15, height)
        columns = int(rect.width // (current * 1.35))
        rows = int(rect.height // pitch)
        if not columns or not rows:
            continue
        col, row, glyphs = 0, 0, []
        for c in text:
            if c == '\n':
                if row:
                    col, row = col + 1, 0
                continue
            if row >= rows:
                col, row = col + 1, 0
            if col >= columns:
                break
            shown = c.translate(VERTICAL_FORMS)
            if not c.isspace():
                if not font.has_glyph(ord(shown)):
                    return None
                width = font.text_length(shown, fontsize=current)
                x = rect.x1 - current * (col * 1.35 + .5) - width / 2
                y = rect.y0 + row * pitch + current * font.ascender
                glyphs.append((shown, x, y))
            row += 1
        else:
            return current, glyphs
    return None


def draw_vertical(page, plan, font_file, color):
    size, glyphs = plan
    name = 'TranslationVertical'
    page.insert_font(fontname=name, fontfile=str(font_file))
    rgb = tuple(((color >> shift) & 255) / 255 for shift in (16, 8, 0))
    for c, x, y in glyphs:
        page.insert_text((x, y), c, fontname=name, fontsize=size, color=rgb, overlay=True)


def extracted_vertical(page, rect):
    # The writer emits glyphs in reading order; spatial text grouping may regroup columns.
    box = fitz.Rect(rect)
    return ''.join(chr(c[0]) for span in page.get_texttrace() for c in span['chars']
                   if box.contains(fitz.Point(c[2])))
