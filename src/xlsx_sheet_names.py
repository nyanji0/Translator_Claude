"""Rename workbook tabs and explicit sheet references without reserializing XML."""
import re
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from src.xlsx_links import Q, XM, fail

CHART = '{http://schemas.openxmlformats.org/drawingml/2006/chart}'
VT = '{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}'
APP = '{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}'
REFERENCE = re.compile(r'"(?:[^"]|"")*"|(?P<quoted>\'(?:[^\']|\'\')+\')!|'
                       r'(?<![\w\]\'])(?P<plain>(?:\[[^\]]+\])?[\w.]+(?::[\w.]+)?)!')


def sheet_name_map(elements):
    names = {}
    used = set()
    for e in elements:
        if not e.metadata.get('sheet_name'):
            continue
        name = e.content
        if (not name.strip() or len(name.encode('utf-16-le')) // 2 > 31
                or re.search(r'[\[\]:*?/\\\x00-\x1f]', name)
                or name.startswith("'") or name.endswith("'") or name.casefold() == 'history'):
            fail(e.source_content, '시트 이름은 31자 이내이며 []:*?/\\ 또는 양끝 작은따옴표를 사용할 수 없습니다.')
        if name.casefold() in used:
            fail(e.source_content, f'번역된 시트 이름 {name!r}가 중복됩니다. 최종 검토에서 구분해 주세요.')
        used.add(name.casefold())
        names[e.source_content] = name
    return names


def rename_reference(text, names, location):
    lookup = {a.casefold(): b for a, b in names.items()}
    def replace(m):
        token = m['quoted'] or m['plain']
        if token is None:
            return m[0]  # String literals are not sheet references.
        raw = token[1:-1].replace("''", "'") if token.startswith("'") else token
        if '[' in raw or ']' in raw:
            return m[0]  # References into another workbook retain their names.
        parts = raw.split(':')
        changed = [lookup.get(p.casefold(), p) for p in parts]
        if changed == parts:
            return m[0]
        return "'" + ':'.join(changed).replace("'", "''") + "'!"
    syntax = re.sub(r'"(?:[^"]|"")*"', '""', text)
    if re.search(r'\bINDIRECT\s*\(', syntax, re.I):
        fail(location, 'INDIRECT로 시트 이름을 구성하는 수식은 탭 이름 변경 전에 직접 확인해 주세요.')
    result = REFERENCE.sub(replace, text)
    # Only the address argument of HYPERLINK is a reference-bearing string.
    def hyperlink(m):
        value = m[2][1:-1].replace('""', '"')
        if not value.startswith('#'):
            return m[0]
        value = '#' + REFERENCE.sub(replace, value[1:])
        return m[1] + '"' + value.replace('"', '""') + '"'
    result = re.sub(r'(\bHYPERLINK\s*\(\s*)("(?:[^"]|"")*")', hyperlink, result, flags=re.I)
    return result


def _patch_xml(data, root, text_updates, attr_updates, location):
    """Edit selected lexical tags, then independently compare against the intended tree."""
    xml = data.decode('utf-8-sig')
    for local in {n.tag.rsplit('}', 1)[-1] for n in set(text_updates) | set(attr_updates)}:
        nodes = [n for n in root.iter() if n.tag.rsplit('}', 1)[-1] == local]
        tag = rf'(?:[\w.-]+:)?{re.escape(local)}'
        attrs = r'''(?:[^<>"']|"[^"]*"|'[^']*')*?'''
        if any(n in text_updates for n in nodes):
            counter = [0]
            def content(m):
                i = counter[0]; counter[0] += 1
                value = text_updates.get(nodes[i]) if i < len(nodes) else None
                if value is None:
                    return m[0]
                return m['open'] + escape(value) + '</'+m['tag']+'>'
            xml = re.sub(rf'(?P<open><(?P<tag>{tag})\b{attrs}>).*?</(?P=tag)>', content, xml, flags=re.S)
        if any(n in attr_updates for n in nodes):
            counter = [0]
            def attributes(m):
                i = counter[0]; counter[0] += 1
                raw = m[0]
                for key, value in attr_updates.get(nodes[i], {}).items() if i < len(nodes) else ():
                    def attr(a):
                        encoded = escape(value, {'"':'&quot;', "'":'&apos;', '\r':'&#13;', '\n':'&#10;'})
                        return a[1] + a[2] + encoded + a[2]
                    raw = re.sub(r'(\s'+re.escape(key)+r'\s*=\s*)([\'"])(.*?)\2', attr, raw, count=1, flags=re.S)
                return raw
            xml = re.sub(rf'<{tag}\b{attrs}/?>', attributes, xml, flags=re.S)
    for node, text in text_updates.items():
        node.text = text
    for node, values in attr_updates.items():
        node.attrib.update(values)
    if ET.tostring(root) != ET.tostring(ET.fromstring(xml)):
        fail(location, '탭 이름·참조 이외의 XML 변경이 감지되어 저장하지 않습니다.')
    return xml.encode('utf-8')


def rename_sheet_parts(book, parts, names, cancel_check=lambda: None):
    if not any(old != new for old, new in names.items()):
        return parts
    result = dict(parts)
    formulas = {Q+t for t in ('f','formula','formula1','formula2','definedName',
                              'calculatedColumnFormula','totalsRowFormula')} | {XM+'f', CHART+'f'}
    for part in book.namelist():
        cancel_check()
        if not part.endswith(('.xml', '.vml')) or part.startswith('xl/externalLinks/'):
            continue
        data = result.get(part, book.read(part))
        root = ET.fromstring(data)
        texts, attrs = {}, {}
        for node in root.iter():
            if (node.tag in formulas or node.tag in ('{urn:schemas-microsoft-com:office:excel}FmlaLink',
                                                     '{urn:schemas-microsoft-com:office:excel}FmlaRange')) and node.text:
                value = rename_reference(node.text, names, part)
                if value != node.text:
                    texts[node] = value
            if part == 'xl/workbook.xml' and node.tag == Q+'sheet' and node.get('name') in names:
                value = names[node.get('name')]
                if value != node.get('name'):
                    attrs[node] = {'name':value}
            if node.tag == Q+'hyperlink' and node.get('location'):
                value = rename_reference(node.get('location'), names, part)
                if value != node.get('location'):
                    attrs[node] = {'location':value}
            if node.tag == Q+'worksheetSource' and node.get('sheet') in names:
                # Pivot sources into external workbooks have an r:id and must stay external.
                if not any(k.endswith('}id') for k in node.attrib):
                    attrs[node] = {'sheet': names[node.get('sheet')]}
            for key in ('fmlaLink', 'fmlaRange'):
                if node.get(key):
                    value = rename_reference(node.get(key), names, part)
                    if value != node.get(key):
                        attrs.setdefault(node, {})[key] = value
        if part == 'docProps/app.xml':
            titles = root.find(APP+'TitlesOfParts/'+VT+'vector')
            # An exact ordered match proves these are worksheet titles, not named ranges.
            if titles is not None and [n.text for n in titles] == list(names):
                texts.update({n: names[n.text] for n in titles if names[n.text] != n.text})
        if texts or attrs:
            result[part] = _patch_xml(data, root, texts, attrs, part)
    return result
