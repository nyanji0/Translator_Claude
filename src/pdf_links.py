"""Preserve original PDF link actions, including named destinations, across redaction."""
import re

import fitz


def link_signature(page, *, destinations_only=False):
    def normalize(value):
        if isinstance(value, (fitz.Rect, fitz.Point)):
            return tuple(round(v, 3) for v in value)
        if isinstance(value, float):
            return round(value, 3)
        return value
    return sorted([repr(sorted((k, normalize(v)) for k, v in link.items()
                               if k not in (('xref', 'id', 'from') if destinations_only else ('xref', 'id'))))
                   for link in page.get_links()])


def plan_links(page, elements):
    """One linked region may use its whole translated box; ambiguous mappings stop."""
    plans = []
    owners = {}
    for link in page.get_links():
        rect = fitz.Rect(link['from']) * page.derotation_matrix
        hits = [el for el in elements if rect.intersects(fitz.Rect(el.bbox)) or
                rect.intersects(fitz.Rect(el.metadata.get('source_bbox', el.bbox)))]
        if hits and (len(hits) != 1 or not link.get('xref') or
                     link['kind'] not in (fitz.LINK_URI, fitz.LINK_GOTO, fitz.LINK_NAMED)):
            raise ValueError('여러 번역 영역에 걸치거나 지원하지 않는 링크입니다. 수동 검토가 필요합니다.')
        if hits:
            el = hits[0]
            if el.element_id in owners:
                raise ValueError('한 번역 영역에 링크가 여러 개 있어 클릭 영역을 자동 배분할 수 없습니다.')
            owners[el.element_id] = True
            rect = fitz.Rect(el.bbox)
        if not link.get('xref'):
            raise ValueError('링크의 원본 주석을 읽을 수 없습니다.')
        plans.append({'link': link, 'rect': rect,
                      'object': page.parent.xref_object(link['xref'], compressed=False),
                      'element_id': hits[0].element_id if hits else None})
    return plans


def detach_links(page, plans):
    for plan in plans:
        page.delete_link(plan['link'])


def restore_links(page, plans):
    """Called with rotation zero. Keep the original action dictionary byte-for-byte."""
    doc = page.parent
    kind, value = doc.xref_get_key(page.xref, 'Annots')
    if kind == 'xref':
        value = doc.xref_object(int(value.split()[0]))
    refs = re.findall(r'\d+\s+\d+\s+R', value) if kind != 'null' else []
    for plan in plans:
        xref = doc.get_new_xref()
        doc.update_object(xref, plan['object'])
        rect = plan['rect'] * ~page.transformation_matrix
        doc.xref_set_key(xref, 'Rect', '[' + ' '.join(str(v) for v in rect) + ']')
        refs.append(f'{xref} 0 R')
    doc.xref_set_key(page.xref, 'Annots', '[' + ' '.join(refs) + ']')
    return doc.reload_page(page)
