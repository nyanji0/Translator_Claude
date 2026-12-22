"""Translate ordinary worksheet strings without round-tripping workbook objects."""
import os
import posixpath
import re
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from src.models import ElementType, ParsedElement
from src.xlsx_links import Links, Formula, inline_options, translatable_option, bounds, fail, validations, X14
from src.xlsx_sheet_names import sheet_name_map, rename_sheet_parts

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
Q = '{' + NS + '}'


def _column(address):
    value = 0
    for char in re.match(r'[A-Z]+', address).group():
        value = value * 26 + ord(char) - ord('A') + 1
    return value


def _unescape_text(text):
    value = re.sub(r'_x([0-9A-Fa-f]{4})_', lambda m: chr(int(m[1], 16)), text)
    return value.encode('utf-16-le', errors='surrogatepass').decode('utf-16-le')


def _target(base, target):
    name = posixpath.normpath(posixpath.join(posixpath.dirname(base), target))
    if target.startswith('/'):
        name = target.lstrip('/')
    if not name.startswith('xl/') or '..' in name.split('/'):
        raise ValueError('엑셀 내부 경로가 올바르지 않습니다.')
    return name


def _relationships(book, part):
    relpath = posixpath.join(posixpath.dirname(part), '_rels', posixpath.basename(part) + '.rels')
    if relpath not in book.namelist():
        return {}
    return {r.get('Id'): (r.get('Type', ''), _target(part, r.get('Target', '')))
            for r in ET.fromstring(book.read(relpath)) if r.get('TargetMode') != 'External'}


def read_xlsx(path, log=lambda _: None):
    elements, pages, warnings, options, names = [], [], [], [], []
    with zipfile.ZipFile(path) as book:
        if len(book.namelist()) != len(set(book.namelist())):
            raise ValueError('중복 내부 파일이 있는 엑셀은 지원하지 않습니다.')
        if any(n.startswith('_xmlsignatures/') or n.endswith('vbaProject.bin') for n in book.namelist()):
            raise ValueError('전자 서명·매크로가 포함된 엑셀은 지원하지 않습니다.')
        root = ET.fromstring(book.read('xl/workbook.xml'))
        if root.tag != Q + 'workbook':
            raise ValueError('지원하지 않는 엑셀 XML 형식입니다. 일반 .xlsx로 저장해 주세요.')
        rels = _relationships(book, 'xl/workbook.xml')
        strings = []
        for kind, part in rels.values():
            if kind.endswith('/sharedStrings'):
                strings = list(ET.fromstring(book.read(part)))
        for index, sheet in enumerate(root.findall(Q + 'sheets/' + Q + 'sheet')):
            kind, part = rels[sheet.get('{' + REL + '}id')]
            name = sheet.get('name')
            pages.append({'sheet': name, 'index': index, 'part': part})
            names.append(ParsedElement(name, ElementType.TABLE_CELL, page_num=index,
                element_id=f'sheet_{index + 1:04d}_name', source_content=name,
                metadata={'sheet': name, 'cell': '시트 탭 이름', 'xlsx_part': part, 'sheet_name': True}))
            if not kind.endswith('/worksheet'):
                continue
            ws = ET.fromstring(book.read(part))
            for number, (dv, formula_node, _) in enumerate(validations(ws)):
                choices = inline_options(formula_node.text or '') if dv.get('type') == 'list' and formula_node is not None else None
                for choice, text in enumerate(choices or []):
                    if translatable_option(text):
                        options.append(ParsedElement(text, ElementType.TABLE_CELL, page_num=index,
                            element_id=f'sheet_{index + 1:04d}_dropdown_{number}_{choice}', source_content=text,
                            metadata={'sheet': name, 'cell': f'드롭다운 {number + 1} 항목 {choice + 1}',
                                      'xlsx_part': part, 'validation': number, 'option': choice}))
            headers = []
            for typ, tablepart in _relationships(book, part).values():
                if typ.endswith('/table'):
                    table = ET.fromstring(book.read(tablepart))
                    if table.get('headerRowCount', '1') != '0':
                        start, _, end = table.get('ref').partition(':')
                        headers.append((int(re.search(r'\d+', start).group()), _column(start), _column(end or start)))
            for cell in ws.findall('.//' + Q + 'sheetData/' + Q + 'row/' + Q + 'c'):
                address = cell.get('r')
                if not address or cell.find(Q + 'f') is not None:
                    continue
                typ = cell.get('t')
                if typ == 's':
                    node = strings[int(cell.findtext(Q + 'v'))]
                elif typ == 'inlineStr':
                    node = cell.find(Q + 'is')
                elif typ == 'str':
                    node = ET.Element(Q + 'is')
                    ET.SubElement(node, Q + 't').text = cell.findtext(Q + 'v', '')
                else:
                    continue
                if node is None:
                    continue
                if node.find(Q + 'r') is not None or any(
                        int(re.search(r'\d+', address).group()) == row and left <= _column(address) <= right
                        for row, left, right in headers):
                    warnings.append(f'{name}!{address}: 글자별 서식 또는 표 머리글은 원문을 유지합니다.')
                    continue
                text = _unescape_text(node.findtext(Q + 't', ''))
                if not text.strip():
                    continue
                elements.append(ParsedElement(text, ElementType.TABLE_CELL, page_num=index,
                    index=len(elements), element_id=f'sheet_{index + 1:04d}_{address}', source_content=text,
                    metadata={'sheet': name, 'cell': address, 'xlsx_part': part}))
            log(f'[정보] 엑셀 시트 분석: {name}')
    for option in options + names:
        option.index = len(elements)
        elements.append(option)
    for warning in warnings:
        log('[WARN] ' + warning)
    return elements, pages, warnings


def _read_links(book):
    root = ET.fromstring(book.read('xl/workbook.xml'))
    rels = _relationships(book, 'xl/workbook.xml')
    sheets = []
    for sheet in root.findall(Q+'sheets/'+Q+'sheet'):
        kind, part = rels[sheet.get('{'+REL+'}id')]
        sheets.append((sheet.get('name'), part, ET.fromstring(book.read(part))))
    return Links(root, sheets)


def normalize_xlsx_links(source, elements):
    """Align existing selected values before the final review snapshot is shown."""
    sheet_name_map(elements)
    with zipfile.ZipFile(source) as book:
        return _read_links(book).normalize(elements)


def _linked_xml(book, elements, cancel_check):
    """Return only intentional dependency edits, leaving every other XML byte intact."""
    links = _read_links(book)
    elements = links.normalize(elements)
    patches = {}
    for group in links.groups:
        if group['options'] is None:
            continue
        values = [group['mapping'][v] for v in group['options']]
        if values == group['options']:
            continue
        if any(any(c in v for c in ',"\r\n') for v in values):
            fail(group['sheet'], '드롭다운 선택지에는 쉼표·따옴표·줄바꿈을 넣을 수 없습니다.')
        formula = '"' + ','.join(values) + '"'
        if len(formula.encode('utf-16-le')) // 2 > 255:
            fail(group['sheet'], '직접 입력 목록의 255자 제한을 넘습니다. 원본에서 셀 범위 목록으로 바꿔 주세요.')
        root = next(r for _, p, r in links.sheets if p == group['part'])
        node = group['formula_node']
        patches.setdefault(group['part'], {})[(node.tag, list(root.iter(node.tag)).index(node))] = formula
    changed = any(a != b for g in links.groups for a, b in g['mapping'].items())
    aliases, formulas = dict(links.aliases), []
    if changed:
        for (scope, name), definition in links.names.items():
            sheet = links.sheets[int(scope)][0] if scope is not None else links.sheets[0][0]
            if name.startswith('_xlnm.') or links.resolve(name, sheet) is not None:
                continue
            parser = Formula(definition, links, sheet, name)
            try:
                rewritten, domains = parser.rewrite()
            except ValueError:
                fail(name, '계산식으로 정의된 이름의 연결을 직접 확인해 주세요: '+definition)
            if rewritten != definition or domains:
                fail(name, '계산식으로 정의된 이름의 연결을 직접 확인해 주세요: '+definition)
        for sheet, part, root in links.sheets:
            # Extension validation rules require a different namespace/reference model.
            if any(n.tag.endswith('}dataValidation') and n.tag not in (Q+'dataValidation', X14+'dataValidation') for n in root.iter()):
                fail(sheet, '확장 형식 드롭다운은 원본에서 일반 데이터 유효성 검사로 바꿔 주세요.')
            for tag in ('f', 'formula', 'formula1', 'formula2'):
                for index, node in enumerate(root.iter(Q+tag)):
                    if tag == 'f' and node.get('t', 'normal') != 'normal':
                        fail(sheet, '공유·배열·데이터 표 수식은 일반 셀 수식으로 바꿔 주세요.')
                    if tag == 'formula1' and inline_options(node.text or '') is not None:
                        continue
                    text = node.text or ''
                    if not text:
                        continue
                    syntax = re.sub(r'"(?:[^"]|"")*"', '""', text)
                    if re.search(r'\b(?:INDIRECT|OFFSET)\s*\(', syntax, re.I) or '[' in syntax:
                        fail(sheet, '동적·구조화·외부 수식 참조를 자동 연결할 수 없습니다: '+text)
                    address = next((c.get('r') for c in root.iter(Q+'c') if c.find(Q+'f') is node), None)
                    formulas.append((sheet, part, tag, index, node, address))
        # Follow ordinary formula aliases, including references on other sheets.
        for _ in range(len(formulas)+1):
            progress = False
            for sheet, part, tag, index, node, address in formulas:
                cancel_check()
                location = f'{sheet}!{address or tag}'
                parser = Formula(node.text, links, sheet, location, aliases)
                try:
                    new, domains = parser.rewrite(links.domains((sheet, bounds(address))) if address else ())
                except ValueError as exc:
                    from src.xlsx_links import XlsxLinkReviewRequired
                    if isinstance(exc, XlsxLinkReviewRequired):
                        raise
                    fail(location, '자동 연결을 지원하지 않는 수식입니다: '+node.text)
                if tag in ('formula', 'formula1', 'formula2') and parser.changed_literal(parser.root, set(range(len(links.groups)))):
                    fail(location, '조건부 서식·유효성 검사의 상대 참조 조건을 직접 확인해 주세요.')
                if address:
                    ref = sheet, bounds(address)
                    if domains - aliases.get(ref, set()):
                        aliases.setdefault(ref, set()).update(domains)
                        progress = True
                if new != node.text:
                    if node.attrib:
                        fail(location, '공유·배열 수식의 선택값은 직접 확인해 주세요.')
                    patches.setdefault(part, {})[(Q+tag, index)] = new
            if not progress:
                break
    result = {}
    for sheet, part, root in links.sheets:
        xml = book.read(part).decode('utf-8-sig')
        for expanded in {tag for tag, _ in patches.get(part, {})}:
            namespace, local = expanded[1:].split('}')
            if namespace == NS:
                tag = local
            else:
                prefixes = set(re.findall(r'xmlns:([\w.-]+)=[\'"]'+re.escape(namespace)+r'[\'"]', xml))
                if len(prefixes) != 1:
                    fail(sheet, '확장 수식의 XML 접두사를 확인할 수 없습니다.')
                tag = next(iter(prefixes))+':'+local
            counter = [0]
            def rewrite(m):
                index = counter[0]
                counter[0] += 1
                value = patches.get(part, {}).get((expanded, index))
                if value is None:
                    return m[0]
                return m[0][:m[0].index('>')+1] + escape(value) + f'</{tag}>'
            xml = re.sub(rf'<{tag}\b[^>]*?(?:/>|>.*?</{tag}>)', rewrite, xml, flags=re.S)
        if changed:
            # Invalidate all formula caches, including transitive dependents.
            def clear_cache(m):
                return re.sub(r'<v\b[^>]*(?:/>|>.*?</v>)', '', m[0], flags=re.S) if re.search(r'<f\b', m[0]) else m[0]
            xml = re.sub(r'<c\b[^>]*?(?:/>|>.*?</c>)', clear_cache, xml, flags=re.S)
        # Confirm the surgical tag edits reached the intended nodes.
        saved = ET.fromstring(xml)
        for (tag, index), value in patches.get(part, {}).items():
            if list(saved.iter(tag))[index].text != value:
                fail(sheet, '지원하지 않는 수식 XML 구조입니다.')
            list(root.iter(tag))[index].text = value
        if changed:
            for cell in root.iter(Q+'c'):
                if cell.find(Q+'f') is not None:
                    for value in list(cell):
                        if value.tag == Q+'v':
                            cell.remove(value)
        if ET.tostring(root) != ET.tostring(saved):
            fail(sheet, '연결 수식 이외의 시트 구조가 변경됐습니다.')
        if xml.encode('utf-8') != book.read(part):
            result[part] = xml.encode('utf-8')
    if changed:
        xml = book.read('xl/workbook.xml').decode('utf-8-sig')
        def recalc(m):
            raw = re.sub(r'\s+(?:calcMode|fullCalcOnLoad|forceFullCalc)\s*=\s*([\'"]).*?\1', '', m[0])
            return raw[:-2] + ' calcMode="auto" fullCalcOnLoad="1" forceFullCalc="1"/>'
        if re.search(r'<calcPr\b[^>]*/>', xml):
            xml = re.sub(r'<calcPr\b[^>]*/>', recalc, xml)
        elif re.search(r'<calcPr\b', xml):
            fail('workbook', '지원하지 않는 재계산 설정 XML 구조입니다.')
        else:
            calc_xml = '<calcPr calcMode="auto" fullCalcOnLoad="1" forceFullCalc="1"/>'
            insertion = re.search(r'<(?:oleSize|customWorkbookViews|pivotCaches|smartTagPr|smartTagTypes|webPublishing|fileRecoveryPr|webPublishObjects|extLst)\b|</workbook>', xml)
            if insertion:
                xml = xml[:insertion.start()] + calc_xml + xml[insertion.start():]
        # Fail rather than silently losing recalculation for namespace-prefixed XML.
        calc = ET.fromstring(xml).find(Q+'calcPr')
        if calc is None or calc.get('forceFullCalc') != '1':
            fail('workbook', '재계산 설정을 저장할 수 없습니다.')
        before, after = ET.fromstring(book.read('xl/workbook.xml')), ET.fromstring(xml)
        for tree in (before, after):
            node = tree.find(Q+'calcPr')
            if node is not None:
                tree.remove(node)
        if ET.tostring(before) != ET.tostring(after):
            fail('workbook', '재계산 설정 이외의 통합 문서 구조가 변경됐습니다.')
        result['xl/workbook.xml'] = xml.encode('utf-8')
    return elements, result


def _verify_sheet_structure(before, after, changed_cells):
    """Only translated text payloads and their string type may differ."""
    roots = [ET.fromstring(data) for data in (before, after)]
    for root in roots:
        cells = {c.get('r'): c for c in root.findall(
            './/' + Q + 'sheetData/' + Q + 'row/' + Q + 'c')}
        if not set(changed_cells).issubset(cells):
            raise ValueError('엑셀 원본 셀 구조 보존 검증에 실패했습니다.')
        for address in changed_cells:
            cell = cells[address]
            cell.attrib.pop('t', None)
            for child in list(cell):
                if child.tag in (Q + 'v', Q + 'is'):
                    cell.remove(child)
    if ET.tostring(roots[0]) != ET.tostring(roots[1]):
        raise ValueError('엑셀 드롭다운·컨트롤·서식 구조 보존 검증에 실패했습니다.')


def export_xlsx(source, output, elements, cancel_check=lambda: None):
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError('원본 엑셀에 덮어쓸 수 없습니다.')
    original, _, _ = read_xlsx(source)
    expected = {e.element_id: e for e in original}
    supplied = {e.element_id: e for e in elements}
    if set(expected) != set(supplied) or len(supplied) != len(elements):
        raise ValueError('엑셀 번역 셀 목록이 원본과 다릅니다.')
    for key, el in supplied.items():
        if el.source_content != expected[key].content or el.translation_status != 'translated':
            raise ValueError('엑셀 셀 원문 또는 번역 상태가 다릅니다: ' + key)
    with zipfile.ZipFile(source) as book:
        elements, linked_parts = _linked_xml(book, elements, cancel_check)
        linked_parts = rename_sheet_parts(book, linked_parts, sheet_name_map(elements), cancel_check)
    supplied = {e.element_id: e for e in elements}
    changes = {}
    for key, el in supplied.items():
        ref = expected[key]
        if el.source_content != ref.content or el.translation_status != 'translated':
            raise ValueError('엑셀 셀 원문 또는 번역 상태가 다릅니다: ' + key)
        text = el.content
        if not text.strip() or len(text.encode('utf-16-le')) // 2 > 32767 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
            raise ValueError('엑셀 셀의 번역문 길이 또는 문자가 잘못되었습니다: ' + key)
        if text != ref.content and 'validation' not in ref.metadata and not ref.metadata.get('sheet_name'):
            changes.setdefault(ref.metadata['xlsx_part'], {})[ref.metadata['cell']] = text
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(suffix='.xlsx', dir=output.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(source) as src, zipfile.ZipFile(temp, 'w') as dst:
            dst.comment = src.comment
            for info in src.infolist():
                cancel_check()
                data = linked_parts.get(info.filename, src.read(info.filename))
                if info.filename in changes:
                    pending = dict(changes[info.filename])
                    xml = data.decode('utf-8-sig')
                    def rewrite(match):
                        raw = match[0]
                        attr = re.search(r'\br\s*=\s*([\'"])(.*?)\1', raw[:raw.index('>')])
                        address = attr[2] if attr else None
                        if address not in pending:
                            return raw
                        text = pending.pop(address)
                        text = re.sub(r'_x[0-9A-Fa-f]{4}_', lambda m: '_x005F_' + m[0][1:], text)
                        opening = raw[:raw.index('>') + 1]
                        opening = re.sub(r'\s+t\s*=\s*([\'"]).*?\1', '', opening)
                        opening = opening[:-1] + ' t="inlineStr">'
                        inner = raw[raw.index('>') + 1:raw.rfind('</c>')]
                        inner = re.sub(r'<(?:v|is)\b[^>]*>.*?</(?:v|is)>', '', inner, flags=re.S)
                        return opening + inner + '<is><t xml:space="preserve">' + escape(text).replace('\r', '&#13;') + '</t></is></c>'
                    # Standard unprefixed worksheets only; other serializations fail safely.
                    xml = re.sub(r'<c\b[^>]*?(?:/>|>.*?</c>)', rewrite, xml, flags=re.S)
                    if pending:
                        raise ValueError('지원하지 않는 엑셀 셀 XML 구조입니다.')
                    ET.fromstring(xml)
                    data = xml.encode('utf-8')
                dst.writestr(info, data)
        with zipfile.ZipFile(source) as src, zipfile.ZipFile(temp) as dst:
            if dst.testzip() is not None:
                raise ValueError('엑셀 저장 검증에 실패했습니다.')
            for name in src.namelist():
                cancel_check()
                if name in changes:
                    _verify_sheet_structure(linked_parts.get(name, src.read(name)), dst.read(name), changes[name])
                if name not in changes and linked_parts.get(name, src.read(name)) != dst.read(name):
                    raise ValueError('엑셀 원본 구조 보존 검증에 실패했습니다.')
        saved, _, _ = read_xlsx(temp)
        if {e.element_id: e.content for e in saved} != {k: e.content for k, e in supplied.items()}:
            raise ValueError('엑셀 번역 셀 검증에 실패했습니다.')
        cancel_check()
        os.replace(temp, output)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return str(output)
