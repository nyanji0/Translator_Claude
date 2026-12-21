"""Conservative source-grounded checks; not a replacement for meaning review."""
import re
import unicodedata
from src.numeric_normalization import normalize_quantities, numeric_structure_issues


def normalize_number_text(value):
    value = re.sub(r'[①-⑳㉑-㉟㊱-㊿]', lambda m: ' ' + unicodedata.normalize('NFKC', m[0]) + ' ', value)
    # Unicode Roman numeral characters are unambiguous before NFKC turns them into letters.
    value = re.sub(r'(?<![Ⅰ-ⅿ])[Ⅰ-Ⅻⅰ-ⅻⅬⅭⅮⅯⅼⅽⅾⅿ](?![Ⅰ-ⅿ])',
                   lambda m: ' ' + str(int(unicodedata.numeric(m[0]))) + ' ', value)
    value = unicodedata.normalize('NFKC', value)
    def clock(match):
        hour = int(match[2])
        if not 1 <= hour <= 12:
            return match[0]
        hour = hour % 12 + (12 if match[1] in ('오후', '午後') else 0)
        return match[1] + ' ' + str(hour) + match[3]
    value = re.sub(r'(오전|오후|午前|午後)\s*(\d{1,2})\s*(시|時)', clock, value)
    return normalize_quantities(value)


def modality_issues(source, translated):
    """Narrow advisory: explicit Japanese prohibition rendered solely as inability."""
    if (re.search(r'[てで]は(?:いけない|ならない|いけません|なりません)', source)
            and re.search(r'수\s*없', translated)
            and not re.search(r'안\s*(?:된|됩|돼)|말아|말라|금지|허용되지', translated)):
        return ['금지 표현이 불가능 표현으로 바뀌었을 수 있습니다. 원문의 허용·금지 의미를 확인하세요.']
    return []


def meaning_risks(source, translated):
    """Conservative review candidates, never automatic substitutions."""
    reasons = modality_issues(source, translated)
    for original, conflicting in [('以上', r'\d+\s*초과'), ('以下', r'\d+\s*미만'),
                                  ('未満', r'\d+\s*이하'), ('超過', r'\d+\s*이상'),
                                  ('約', r'정확히\s*\d+'), ('毎回', r'총\s*\d+')]:
        if original in source and re.search(conflicting, translated):
            reasons.append(f'수량 조건({original})의 의미가 달라졌을 수 있습니다. 범위·근사·반복 조건을 확인하세요.')
    if ('以外' in source and not re.search(r'이외|외의|외에|제외|아닌|빼고|말고|제외한', translated)):
        reasons.append('원문의 제외 조건(以外)이 번역에서 빠졌을 수 있습니다. 허용·금지 대상을 대조하세요.')
    if re.search(r'させ(?:ろ|て)|らせ(?:ろ|て)', source) and re.search(r'해\s*줘|때려\s*줘', translated):
        reasons.append('행동 허용 요청이 상대에게 행동을 요구하는 말로 바뀌었을 수 있습니다. 행위 주체를 확인하세요.')
    if re.search(r'\)\s*\}\s*,\s*\{', translated) and not re.search(r'\)\s*\}\s*,\s*\{', source):
        reasons.append('번역문에 구조화 응답 기호가 섞였습니다.')
    return reasons


def sentence_units(text):
    """Split punctuation even without spaces; retain decimal/version numbers."""
    # Common abbreviations aren't sentence boundaries inside a name/label.
    text = re.sub(r'\b(?:Mr|Mrs|Ms|Dr|Prof|e\.g|i\.e)\.',
                  lambda m: m[0].replace('.', '\uFFF0'), text)
    return [s.strip('「」『』“”" \t\r\n').replace('\uFFF0','.') for s in re.split(
        r'(?:[。！？!?]+|(?<!\d)\.+|\.+(?!\d)|\n+)', text)
        if s.strip('「」『』“”" \t\r\n')]


def core_action_risks(source, translated):
    """Clause-local action confusions. Advisory only; never force synonyms."""
    source = unicodedata.normalize('NFKC', source)
    src, dst = sentence_units(source), sentence_units(translated)
    # Without reliable alignment, flag the whole relevant action for review.
    pairs = list(zip(src, dst)) if len(src) == len(dst) else [(source, translated)]
    risks = []
    for a, b in pairs:
        if (re.search(r'触れ合|(?:身体|体|生者|亡者|手|肌).{0,8}触れ', a) and
                re.search(r'만나|만날|만남', b)):
            risks.append('핵심 동작 확인: 신체 접촉(触れる/触れ合う)이 만남으로 바뀌었을 수 있습니다. 대상·부정·가능 조건을 대조하세요.')
        # Split coordinated clauses so opposite actions on different objects
        # don't create a warning. If alignment is unknown, keep advisory checks.
        ac = [c for c in re.split(r'てから|してから|[、;；]|(?<=めて)|(?<=じて)', a) if c.strip()]
        bc = [c for c in re.split(r'(?<=고)\s+|(?:한|은)\s*뒤에?\s*|[;；]', b) if c.strip()]
        action_pairs = list(zip(ac, bc)) if len(ac)==len(bc) else [(a,b)]
        if any((re.search(r'閉め|閉じ', sa) and re.search(r'열[어었고면지]|엽니다|연다', sb)) or
               (re.search(r'開け', sa) and re.search(r'닫', sb)) for sa,sb in action_pairs):
            risks.append('핵심 동작 확인: 닫기와 열기의 방향을 대조하세요.')
        if any(re.search(r'渡す|手渡', sa) and re.search(r'받[아았는]|받는다', sb)
               for sa,sb in action_pairs):
            risks.append('핵심 동작 확인: 주는 사람과 받는 사람의 역할을 대조하세요.')
    return list(dict.fromkeys(risks))


def adjacent_duplicate_issues(elements, translations):
    """Flag shared full sentences only in neighboring, related reading regions."""
    from src.source_review import shares_reading_flow
    issues = []
    for a, b in zip(elements, elements[1:]):
        if not shares_reading_flow(a, b):
            continue
        source_a, source_b = a.source_content or a.content, b.source_content or b.content
        normalize = lambda text: re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).strip('「」『』“”"\'。.!?！？')
        if normalize(source_a) == normalize(source_b):
            continue  # Intentional source repetition.
        left, right = translations.get(a.element_id, ''), translations.get(b.element_id, '')
        sentences = lambda text: {s.strip() for s in re.split(r'(?<=[.!?。！？])\s*|\n+', text) if len(s.strip()) >= 12}
        source_sentences = lambda text: {normalize(s) for s in re.split(r'(?<=[。！？.!?])\s*|\n+', text) if len(normalize(s)) >= 8}
        if source_sentences(source_a) & source_sentences(source_b):
            continue  # Repeated refrains/dialogue must not be automatically removed.
        common = {normalize(s) for s in sentences(left)} & {normalize(s) for s in sentences(right)}
        if not common:
            # A fragment may borrow several following sentences without sharing
            # their first/last punctuation. Require a long, word-rich overlap.
            from difflib import SequenceMatcher
            l, r = normalize(left), normalize(right)
            match = SequenceMatcher(None, l, r, autojunk=False).find_longest_match()
            shared = l[match.a:match.a + match.size]
            if len(shared) >= 28 and len(re.findall(r'[가-힣]', shared)) >= 20:
                common = {shared}
        if common:
            issues.append({'page': a.page_num+1, 'element_id': a.element_id,
                'code': 'adjacent_translation_duplicate', 'kind': 'addition', 'severity': 'uncertain',
                'source_quote': source_a, 'translation_quote': sorted(common)[0],
                'reason': '인접 문단과 같은 번역 문장이 반복됩니다. 원문의 반복인지 참고 문맥 혼입인지 확인하세요.',
                'suggestion': '두 원문을 대조해 각 영역의 문장만 남기세요.',
                'reviewed_translation': left, 'related_element_id': b.element_id})
    return issues


def addition_issues(source, translated, context=None, allowed_targets=()):
    # Circled list markers must not fuse with adjacent values: ①15 is 1 + 15, not 115.
    source, translated = (normalize_number_text(s) for s in (source, translated))
    allowed = normalize_number_text('\n'.join(allowed_targets))
    issues = []
    from src.residual_review import prompt_echo
    if prompt_echo(source, translated):
        issues.append('번역문에 번역 지시문이 추가되었습니다.')
    if re.search(r'\)\s*\}\s*,\s*\{', translated) and not re.search(r'\)\s*\}\s*,\s*\{', source):
        issues.append('번역문에 구조화 응답 기호가 추가되었습니다.')
    # Compare values, not formatting/count: １０ and 10, or 1,000 and 1000 agree.
    numbers = lambda s: set(re.findall(r'\d+(?:\.\d+)?', re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', s)))
    # Written numerals may legitimately become digits. Leave these to semantic review.
    if numbers(translated) - numbers(source + '\n' + allowed):
        issues.append('원문에 없는 숫자가 추가되었습니다.')
    issues.extend(numeric_structure_issues(source + '\n' + allowed, translated))
    # Unicode word boundaries reject Japanese/Korean immediately before a stat.
    # Only Latin identifier prefixes should prevent matching (e.g. CHAMP1).
    stats = lambda s: set(re.findall(r'(?<![A-Za-z_])(?:STR|CON|POW|DEX|APP|SIZ|INT|EDU|HP|MP|SAN)\s*[:=：]?\s*\d+', s, re.I))
    normalize_stats = lambda values: {re.sub(r'[\s:=]+', '', v).upper() for v in values}
    if normalize_stats(stats(translated)) - normalize_stats(stats(source + '\n' + allowed)):
        issues.append('원문에 없는 능력치 표기가 추가되었습니다.')
    for value in (context or {}).values():
        if not isinstance(value, str):
            continue
        for line in value.splitlines():
            line = line.strip()
            if len(line) >= 12 and line in translated and line not in source and line not in allowed:
                issues.append('참고 문맥의 문장이 번역 대상에 추가되었습니다.')
                break
    for phrase in ('영문 그대로 사용', '이름 그대로 표기', '(내용 없음)', '번역어 직접 입력'):
        if phrase in translated and phrase not in source and phrase not in allowed:
            issues.append('번역문에 작업 지시 또는 자리표시자가 추가되었습니다.')
    return issues


def numeric_review_only(problems):
    """Only numeric guard findings may be deferred; malformed output stays fatal."""
    prefixes = ('원문에 없는 숫자가 추가되었습니다.', '원문에 없는 능력치 표기가 추가되었습니다.',
                '주사위 식이 변경되거나 추가되었습니다.', '수량의 값·단위 또는 날짜·시간의 연결이 달라졌습니다:')
    return bool(problems) and all(p.startswith(prefixes) for p in problems)
