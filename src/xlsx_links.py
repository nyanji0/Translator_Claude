"""Conservative dropdown dependencies; never translate formula syntax with an LLM."""
import re
from dataclasses import replace

Q = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
X14 = '{http://schemas.microsoft.com/office/spreadsheetml/2009/9/main}'
XM = '{http://schemas.microsoft.com/office/excel/2006/main}'
CELL = r'\$?[A-Za-z]{1,3}\$?[1-9][0-9]*'
AREA = rf'(?:{CELL}(?::{CELL})?|\$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}}|\$?[1-9][0-9]*:\$?[1-9][0-9]*)'
SHEET = r"(?:'(?:[^']|'')+'|[^\s!+*/^&=<>(),;:\[\]\"]+)"
REF = re.compile(rf'(?:(?P<sheet>{SHEET})!)?(?P<area>{AREA})$', re.I)


class XlsxLinkReviewRequired(ValueError):
    """A dependency cannot safely be rewritten without user review."""


def fail(location, reason):
    raise XlsxLinkReviewRequired(f'엑셀 연결 검토 필요: {location}: {reason}')


def col(text):
    value = 0
    for c in text.upper():
        value = value * 26 + ord(c) - 64
    return value


def bounds(area):
    area = area.replace('$', '').upper()
    first, _, last = area.partition(':')
    last = last or first
    def point(s, end):
        if s.isalpha():
            return col(s), 1048576 if end else 1
        if s.isdigit():
            return 16384 if end else 1, int(s)
        m = re.fullmatch(r'([A-Z]+)([0-9]+)', s)
        return col(m[1]), int(m[2])
    a, b = point(first, False), point(last, True)
    if not (1 <= a[0] <= b[0] <= 16384 and 1 <= a[1] <= b[1] <= 1048576):
        raise ValueError('셀 범위가 올바르지 않습니다: ' + area)
    return a + b


def intersects(a, b):
    return a[0] == b[0] and not (a[1][2] < b[1][0] or b[1][2] < a[1][0]
                                 or a[1][3] < b[1][1] or b[1][3] < a[1][1])


def inline_options(formula):
    if re.fullmatch(r'"(?:[^"]|"")*"', formula or ''):
        return formula[1:-1].replace('""', '"').split(',')
    return None


def translatable_option(text):
    return bool(text.strip()) and not re.fullmatch(r'[+\-]?[0-9]+(?:\.[0-9]+)?', text.strip())


def validations(root):
    """Standard validation and Office 2010 cross-sheet validation share a plan."""
    result = [(v, v.find(Q+'formula1'), v.get('sqref', ''))
              for v in root.findall(Q+'dataValidations/'+Q+'dataValidation')]
    result.extend((v, v.find(X14+'formula1/'+XM+'f'), v.findtext(XM+'sqref', ''))
                  for v in root.iter(X14+'dataValidation'))
    return result


class Links:
    def __init__(self, workbook, sheets):
        self.sheets = sheets  # [(name, part, root)]
        self.sheet_names = {name.casefold(): name for name, _, _ in sheets}
        self.names = {}
        for n in workbook.findall(Q+'definedNames/'+Q+'definedName'):
            self.names[(n.get('localSheetId'), n.get('name', '').casefold())] = n.text or ''
        self.groups = []
        self.bindings = []
        self.aliases = {}
        for index, (name, part, root) in enumerate(sheets):
            for number, (dv, formula_node, sqref) in enumerate(validations(root)):
                if dv.get('type') != 'list':
                    continue
                formula = formula_node.text or '' if formula_node is not None else ''
                options = inline_options(formula)
                refs = None if options is not None else self.resolve(formula, name)
                targets = [self.resolve(a, name) for a in sqref.split()]
                if not targets or any(t is None for t in targets):
                    fail(name, '지원하지 않는 드롭다운 적용 범위입니다.')
                self.groups.append(dict(sheet=name, part=part, index=index, number=number,
                    formula=formula, formula_node=formula_node, options=options, source=refs, targets=targets, mapping={}))
        self._discover_inputs()

    def _discover_inputs(self):
        formulas = []
        for sheet, _, root in self.sheets:
            for cell in root.iter(Q+'c'):
                text = cell.findtext(Q+'f')
                if not text:
                    continue
                parser = Formula(text, self, sheet, f'{sheet}!{cell.get("r")}', self.aliases)
                try:
                    if parser.peek() == '=':
                        parser.take()
                    node = parser.parse()
                    if parser.pos == len(parser.tokens):
                        formulas.append((parser, node, (sheet, bounds(cell.get('r')))))
                except ValueError:
                    pass  # Export preflight reports unsupported syntax if options change.
        for _ in range(len(formulas)+2):
            progress = False
            for parser, node, ref in formulas:
                domain = parser.domain(node)
                if domain - self.aliases.get(ref, set()):
                    self.aliases.setdefault(ref, set()).update(domain)
                    progress = True
                for target, domains, criteria in parser.linked_inputs(node):
                    for d in domains:
                        binding = (target, d, criteria)
                        if binding not in self.bindings:
                            self.bindings.append(binding)
                            progress = True
            if not progress:
                break

    def resolve(self, text, sheet, visited=()):
        text = text.strip().removeprefix('=')
        m = REF.fullmatch(text)
        if m:
            target = m['sheet'] or sheet
            if target.startswith("'"):
                target = target[1:-1].replace("''", "'")
            target = self.sheet_names.get(target.casefold())
            if target is None:
                return None
            return target, bounds(m['area'])
        index = next((str(i) for i, s in enumerate(self.sheets) if s[0] == sheet), None)
        key = (index, text.casefold())
        if key not in self.names:
            key = (None, text.casefold())
        if key not in self.names or key in visited:
            return None
        # Relative named ranges have context-dependent semantics.
        definition = self.names[key]
        if '$' not in definition and REF.fullmatch(definition):
            return None
        return self.resolve(definition, sheet, visited + (key,))

    def normalize(self, elements):
        for _ in range(len(self.groups)+2):
            updated = self._normalize_once(elements)
            if [e.content for e in updated] == [e.content for e in elements]:
                return updated
            elements = updated
        fail('workbook', '목록 원본과 선택 셀의 순환 연결을 확인해 주세요.')

    def _normalize_once(self, elements):
        by_option = {(e.metadata.get('xlsx_part'), e.metadata.get('validation'),
                      e.metadata.get('option')): e for e in elements if 'validation' in e.metadata}
        cells = [e for e in elements if 'validation' not in e.metadata and not e.metadata.get('sheet_name')]
        for group in self.groups:
            mapping = group['mapping'] = {}
            if group['options'] is not None:
                pairs = [(old, by_option[(group['part'], group['number'], i)].content
                          if translatable_option(old) else old)
                         for i, old in enumerate(group['options'])]
            elif group['source'] is not None:
                for name, _, root in self.sheets:
                    for cell in root.iter(Q+'c'):
                        if cell.find(Q+'f') is not None and intersects(group['source'], (name, bounds(cell.get('r')))):
                            fail(group['sheet'], '수식으로 생성한 목록 원본은 일반 문자열 범위로 바꿔 주세요.')
                pairs = [(e.source_content, e.content) for e in cells
                         if intersects(group['source'], (e.metadata['sheet'], bounds(e.metadata['cell'])))]
            else:
                fail(group['sheet'], '드롭다운의 동적·외부 참조를 자동 연결할 수 없습니다: '+group['formula'])
            for old, new in pairs:
                if old in mapping and mapping[old] != new:
                    fail(group['sheet'], f'목록 원어 {old!r}의 번역이 서로 다릅니다. 목록 번역을 통일해 주세요.')
                mapping[old] = new
            # Prevent different options from collapsing into a single selectable value.
            inverse = {}
            for old, new in mapping.items():
                if new.casefold() in inverse and inverse[new.casefold()] != old:
                    fail(group['sheet'], f'서로 다른 선택지가 같은 번역어 {new!r}가 됩니다.')
                inverse[new.casefold()] = old
        result = []
        for e in elements:
            if 'validation' in e.metadata or e.metadata.get('sheet_name'):
                result.append(e)
                continue
            ref = e.metadata['sheet'], bounds(e.metadata['cell'])
            choices = {g['mapping'][e.source_content] for g in self.groups
                       if any(intersects(ref, r) for r in g['targets']) and e.source_content in g['mapping']}
            for target, domain, criteria in self.bindings:
                if not intersects(ref, target):
                    continue
                value = re.sub(r'^(<>|>=|<=|=|>|<)', '', e.source_content) if criteria else e.source_content
                if value in self.groups[domain]['mapping']:
                    choices.add(self.translate_literal(e.source_content, {domain}, str(ref), criteria))
            if len(choices) > 1:
                fail(f'{ref[0]}!{e.metadata["cell"]}', '겹치는 드롭다운의 번역어가 다릅니다.')
            result.append(replace(e, content=next(iter(choices))) if choices else e)
        return result

    def domains(self, ref):
        if ref is None:
            return set()
        return ({i for i, g in enumerate(self.groups)
                 if any(intersects(ref, r) for r in g['targets'] + ([g['source']] if g['source'] else []))}
                | {d for r, d, _ in self.bindings if intersects(ref, r)})

    def translate_literal(self, value, domains, location, criteria=False):
        prefix = ''
        if criteria:
            m = re.match(r'^(<>|>=|<=|=|>|<)', value)
            if m:
                prefix, value = m[0], value[len(m[0]):]
        values = {self.groups[i]['mapping'][value] for i in domains
                  if value in self.groups[i]['mapping']}
        if len(values) > 1:
            fail(location, f'수식의 {value!r}에 대응하는 선택지 번역이 여러 개입니다.')
        translated = next(iter(values)) if values else value
        if criteria and translated != value:
            translated = translated.replace('~', '~~').replace('*', '~*').replace('?', '~?')
            if not prefix and translated.startswith(('=', '<', '>')):
                prefix = '='
        return prefix + translated


# Token offsets let us change literal contents while preserving formula syntax verbatim.
TOKEN = re.compile(rf'\s+|"(?:[^"]|"")*"|(?:{SHEET}!)?{AREA}(?![\w.!(])|'
                   r'\#(?:REF!|VALUE!|DIV/0!|N/A|NAME\?|NUM!|NULL!|SPILL!|CALC!)|'
                   r'[0-9]+(?:\.[0-9]*)?(?:[Ee][+\-]?[0-9]+)?|[^\W\d][\w.]*|<>|<=|>=|.', re.UNICODE)


class Formula:
    def __init__(self, text, links, sheet, location, aliases=None):
        self.text, self.links, self.sheet, self.location = text, links, sheet, location
        self.tokens = [(m[0], m.start(), m.end()) for m in TOKEN.finditer(text) if not m[0].isspace()]
        self.pos, self.edits = 0, {}
        self.aliases = aliases if aliases is not None else {}

    def peek(self):
        return self.tokens[self.pos][0] if self.pos < len(self.tokens) else ''

    def take(self):
        i = self.pos
        self.pos += 1
        return i

    def parse(self, minimum=0):
        token = self.peek()
        if not token:
            raise ValueError('빈 수식')
        i = self.take()
        if token in ('+', '-'):
            node = ('unary', i, [self.parse(6)])
        elif token == '(':
            node = ('group', i, [self.parse()])
            if self.peek() != ')':
                raise ValueError('괄호')
            self.take()
        elif self.peek() == '(':
            self.take()
            args = []
            if self.peek() != ')':
                while True:
                    args.append(('empty', i, []) if self.peek() in (',', ')') else self.parse())
                    if self.peek() != ',':
                        break
                    self.take()
            if self.peek() != ')':
                raise ValueError('함수 인수')
            self.take()
            node = ('call', i, args)
        else:
            node = ('string' if token.startswith('"') else 'atom', i, [])
        while self.peek() == '%':
            node = ('unary', self.take(), [node])
        precedence = {'=':1, '<>':1, '<':1, '>':1, '<=':1, '>=':1, '&':2,
                      '+':3, '-':3, '*':4, '/':4, '^':5}
        while self.peek() in precedence and precedence[self.peek()] >= minimum:
            op = self.take()
            node = ('binary', op, [node, self.parse(precedence[self.tokens[op][0]] + 1)])
        return node

    def domain(self, node):
        kind, i, args = node
        if kind == 'atom':
            ref = self.links.resolve(self.tokens[i][0], self.sheet)
            found = self.links.domains(ref)
            if ref:
                for alias, domains in self.aliases.items():
                    if intersects(ref, alias):
                        found |= domains
            return found
        if kind == 'group':
            return self.domain(args[0])
        if kind == 'call':
            name = self.tokens[i][0].upper()
            if name == 'IF':
                return set().union(*(self.domain(a) for a in args[1:]))
            if name in ('IFERROR', 'IFNA'):
                return set().union(*(self.domain(a) for a in args))
        return set()

    def input_domains(self, node):
        return self.domain(node) | set().union(*(self.input_domains(a) for a in node[2]))

    def changed_literal(self, node, domains):
        if node[0] == 'string':
            if node[1] in self.edits:
                return False
            value = self.tokens[node[1]][0][1:-1].replace('""', '"')
            return self.links.translate_literal(value, domains, self.location, True) != value
        return any(self.changed_literal(a, domains) for a in node[2])

    def linked_inputs(self, node):
        kind, i, args = node
        found = []
        for a in args:
            found.extend(self.linked_inputs(a))
        pairs = []
        if kind == 'binary' and self.tokens[i][0] in ('=', '<>', '<', '>', '<=', '>='):
            pairs = [(args[0], args[1], False), (args[1], args[0], False)]
        if kind == 'call':
            name = self.tokens[i][0].upper()
            if name in ('COUNTIF', 'SUMIF', 'AVERAGEIF') and len(args)>=2:
                pairs = [(args[1], args[0], True)]
            elif name in ('COUNTIFS', 'SUMIFS', 'AVERAGEIFS'):
                start = 0 if name == 'COUNTIFS' else 1
                pairs = [(args[j+1], args[j], True) for j in range(start, len(args)-1, 2)]
            elif name in ('MATCH', 'XMATCH', 'VLOOKUP', 'HLOOKUP', 'XLOOKUP') and len(args)>=2:
                pairs = [(args[0], args[1], False)]
            elif name == 'EXACT' and len(args)==2:
                pairs = [(args[0], args[1], False), (args[1], args[0], False)]
        for target, origin, criteria in pairs:
            while target[0] == 'group':
                target = target[2][0]
            ref = self.links.resolve(self.tokens[target[1]][0], self.sheet) if target[0] == 'atom' else None
            domains = self.domain(origin)
            if ref and domains:
                found.append((ref, domains, criteria))
        return found

    def literal(self, node, domains, criteria=False):
        kind, i, args = node
        if kind == 'group':
            return self.literal(args[0], domains, criteria)
        if domains and kind not in ('string', 'atom', 'empty'):
            fail(self.location, '조건 문자열을 조합·가공하는 수식은 직접 확인해 주세요.')
        if kind != 'string' or not domains:
            return
        value = self.tokens[i][0][1:-1].replace('""', '"')
        result = self.links.translate_literal(value, domains, self.location, criteria)
        if criteria and ('*' in value or '?' in value or '~' in value):
            fail(self.location, '와일드카드 조건의 번역 연결은 직접 확인해 주세요.')
        if result != value:
            self.edits[i] = '"' + result.replace('"', '""') + '"'

    def visit(self, node):
        kind, i, args = node
        for arg in args:
            self.visit(arg)
        if kind == 'binary' and self.tokens[i][0] in ('=', '<>', '<', '>', '<=', '>='):
            for left, right in (args, args[::-1]):
                if not self.domain(right) and self.changed_literal(left, self.input_domains(right)):
                    fail(self.location, '선택값을 가공한 비교 수식은 직접 확인해 주세요.')
            self.literal(args[0], self.domain(args[1]))
            self.literal(args[1], self.domain(args[0]))
        if kind == 'call':
            name = self.tokens[i][0].upper()
            if name in ('COUNTIF', 'SUMIF', 'AVERAGEIF') and len(args) >= 2:
                self.literal(args[1], self.domain(args[0]), True)
            elif name in ('COUNTIFS', 'SUMIFS', 'AVERAGEIFS'):
                start = 0 if name == 'COUNTIFS' else 1
                for j in range(start, len(args)-1, 2):
                    self.literal(args[j+1], self.domain(args[j]), True)
            elif name in ('MATCH', 'XMATCH', 'VLOOKUP', 'HLOOKUP', 'XLOOKUP') and len(args) >= 2:
                domains = self.domain(args[1])
                if any(a != b for d in domains for a, b in self.links.groups[d]['mapping'].items()):
                    mode_index = {'MATCH':2, 'XMATCH':2, 'VLOOKUP':3, 'HLOOKUP':3, 'XLOOKUP':4}[name]
                    mode = self.tokens[args[mode_index][1]][0].upper() if len(args)>mode_index else None
                    if mode not in ('0', 'FALSE') and not (mode is None and name in ('XMATCH', 'XLOOKUP')):
                        fail(self.location, '근사·와일드카드 조회 수식은 번역 후 정렬과 일치 방식을 직접 확인해 주세요.')
                    search_index = {'XMATCH':3, 'XLOOKUP':5}.get(name)
                    if search_index is not None and len(args)>search_index:
                        if args[search_index][0] != 'atom' or self.tokens[args[search_index][1]][0] != '1':
                            fail(self.location, '조회 수식의 검색 순서를 직접 확인해 주세요.')
                self.literal(args[0], self.domain(args[1]))
            elif name == 'EXACT' and len(args) == 2:
                self.literal(args[0], self.domain(args[1]))
                self.literal(args[1], self.domain(args[0]))
            elif name == 'SWITCH' and len(args) >= 3:
                for arg in args[1:-1:2]:
                    self.literal(arg, self.domain(args[0]))
            elif name not in ('IF', 'IFS', 'IFERROR', 'IFNA', 'CHOOSE', 'AND', 'OR', 'NOT'):
                domains = self.input_domains(node)
                if domains and any(self.changed_literal(a, domains) for a in args):
                    fail(self.location, f'{name} 함수의 선택값 연결은 직접 확인해 주세요.')

    def output_literals(self, node, domains):
        kind, i, args = node
        if kind in ('string', 'group'):
            if kind == 'group':
                self.output_literals(args[0], domains)
            else:
                self.literal(node, domains)
        elif kind == 'call':
            name = self.tokens[i][0].upper()
            if name in ('IF', 'CHOOSE'):
                for arg in args[1:]:
                    self.output_literals(arg, domains)
            elif name in ('IFERROR', 'IFNA'):
                for arg in args:
                    self.output_literals(arg, domains)
            elif name == 'IFS':
                for arg in args[1::2]:
                    self.output_literals(arg, domains)

    def rewrite(self, output_domains=()):
        if self.peek() == '=':
            self.take()
        node = self.parse()
        self.root = node
        if self.pos != len(self.tokens):
            raise ValueError('지원하지 않는 수식 구문')
        self.visit(node)
        self.output_literals(node, output_domains)
        text = self.text
        for i in sorted(self.edits, reverse=True):
            _, start, end = self.tokens[i]
            text = text[:start] + self.edits[i] + text[end:]
        return text, self.domain(node)
