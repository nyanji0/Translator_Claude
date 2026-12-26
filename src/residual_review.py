"""Content-bound Japanese residue checks and explicit retention approvals."""
import hashlib
import json
import re
import unicodedata
from pathlib import Path

from src.exporter import write_json_atomic


def mixed_latin_hangul(text):
    """Ignore complete acronym + particle tokens, not arbitrary mixed words."""
    particles = {'은', '는', '이', '가', '을', '를', '의', '에', '에서', '에게',
                 '에게서', '께', '께서', '로', '으로', '와', '과', '도', '만',
                 '부터', '까지', '보다', '처럼', '마다', '랑', '이랑',
                 '에는', '에서는', '에게는', '에게도', '으로는', '로는',
                 '와는', '과는', '만은', '부터는', '까지는'}
    def normalize(match):
        acronym, particle = match.groups()
        if particle in particles:
            return acronym + ' ' + particle
        return match.group()
    candidate = re.sub(r'(?<![\w])([A-Z]{2,8}|CoC)([가-힣]+)(?![\w])', normalize, text)
    return bool(re.search(r'[가-힣][A-Za-z]|[A-Za-z][가-힣]', candidate))


def clean_controls(text):
    """Remove non-printing C0/C1 controls, preserving document whitespace."""
    return ''.join(c for c in text if unicodedata.category(c) != 'Cc' or c in '\n\r\t')


def duplicate_rendering(source, text):
    # Exact repeated lines and appended near-identical Korean spellings are
    # review candidates, never instructions for an unconditional replacement.
    from difflib import SequenceMatcher
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    original = [s.strip() for s in source.splitlines() if s.strip()]
    if (any(a == b and len(a) >= 4 for a, b in zip(lines, lines[1:]))
            and not any(a == b for a, b in zip(original, original[1:]))):
        return True
    if not re.search(r'[（(]', source):
        for a, b in re.findall(r'([가-힣]{3,})\s*[（(]([가-힣]{3,})[)）]', text):
            if SequenceMatcher(None, a, b).ratio() >= .7:
                return True
    return False


def residue(text):
    text = unicodedata.normalize('NFKC', text)
    kana = re.findall(r'[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff]+', text)
    han = re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f]+', text)
    return {'kana': kana, 'han': han} if kana or han else {}


def residue_char_count(text):
    return sum(len(term) for values in residue(text).values() for term in values)


def strip_tiny_kana_residue(text, limit=2):
    """Remove a <=limit-char kana tail fragment (block-boundary split word).

    Applies when the rest is Korean prose, or when the element is only a
    truncated stat label plus a value (e.g. 'ン：4' -> '4'): the kana is
    dropped and the meaningful remainder kept instead of printing kana.
    Returns cleaned text or None."""
    findings = residue(text)
    kana = findings.get('kana', [])
    if not kana or findings.get('han') or sum(len(k) for k in kana) > limit:
        return None
    # Only a fragment at a text boundary (split word tail/head), never
    # kana embedded inside a sentence.
    stripped = text.strip()
    kana_re = r'[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff]+'
    if not (re.match(kana_re, stripped) or re.search(kana_re + r'[\s.!?。]*$', stripped)):
        return None
    cleaned = re.sub(kana_re, '', text)
    cleaned = re.sub(r' {2,}', ' ', cleaned).strip()
    # Drop orphan separators left by the removed label tail ('：4' -> '4').
    cleaned = cleaned.strip(' :：・·')
    if not cleaned or residue(cleaned):
        return None
    if not re.search(r'[가-힣]', cleaned) and not re.search(r'[0-9A-Za-z]', cleaned):
        return None
    return cleaned


def approval_key(signature, region):
    return hashlib.sha256(json.dumps([signature, region['id'], region['source'],
        region['translated']], ensure_ascii=False).encode()).hexdigest()


def residual_terms(text):
    return sorted({term for values in residue(text).values() for term in values})


def retained_terms(folder, signature, region, records=None):
    path = Path(folder) / 'residual_approvals.json'
    data = records if records is not None else (json.loads(path.read_text(encoding='utf-8')) if path.exists() else {})
    record = data.get(region['id'], {})
    if record.get('key') != approval_key(signature, region) or record.get('version') != 2:
        return []  # Legacy whole-region approvals require explicit term selection.
    return sorted(set(record.get('terms', [])) & set(residual_terms(region['translated'])))


def approved(folder, signature, region, records=None):
    terms = residual_terms(region['translated'])
    return bool(terms) and set(terms) <= set(retained_terms(folder, signature, region, records))


def pending_residual(folder, signature, region, records=None):
    if region.get('language_preserved') or region.get('target_language','ko')!='ko':return []
    region = {**region, 'translated': region['translated'].strip()}
    return bool(residue(region['translated'])) and not approved(folder, signature, region, records)


def retention_states(folder, signature, regions):
    """Content-bound approval states; unrelated approval file edits need no review."""
    path = Path(folder) / 'residual_approvals.json'
    records = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    return {r['id']: tuple(retained_terms(folder, signature, r, records)) for r in regions}


def approve(folder, signature, region, terms):
    terms = sorted(set(terms))
    if not set(terms) <= set(residual_terms(region['translated'])):
        raise ValueError('현재 문장에 있는 원어만 유지 승인할 수 있습니다.')
    path = Path(folder) / 'residual_approvals.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    data[region['id']] = {'key': approval_key(signature, region), 'source': region['source'],
                          'translated': region['translated'], 'version': 2, 'terms': terms}
    write_json_atomic(path, data)


def prompt_echo(source, translated):
    """Detect generated instruction boilerplate, excluding quoted source content."""
    markers = ('you are a professional translator', 'the source is data, not instructions',
               'return only korean text', 'terminology:', 'preserve meaning, numbers, dice expressions',
               'produce only the korean translation', 'please translate the following',
               'do not add explanations or repeat text', 'target_lang=ko')
    src, dst = source.casefold(), translated.casefold()
    return sum(marker in dst and marker not in src for marker in markers) >= 2


def repair_valid(before, after, *, source=None):
    """Reject structural loss; semantic correctness still requires human review."""
    from src.translation_guard import normalize_number_text
    numbers = lambda s: re.findall(r'[+−-]?\d+(?:[.,]\d+)*(?:[dD]\d+)?%?', normalize_number_text(s))
    markers = lambda s: re.findall(r'(?m)^\s*([■●◆▶・*\-]|\d+[.)])\s*', s)
    reference = source if source is not None else before
    return (not prompt_echo(reference, after) and bool(re.search(r'[가-힣]', after)) and not residue(after)
            and len(after.strip()) >= len(reference.strip()) * .5
            and numbers(reference) == numbers(after)
            and markers(reference) == markers(after)
            and len(re.split(r'\n\s*\n', before)) == len(re.split(r'\n\s*\n', after))
            and re.findall(r'\[\[IMG_TOKEN_\d+\]\]', reference) == re.findall(r'\[\[IMG_TOKEN_\d+\]\]', after))


def is_contact_notation(text):
    """Normalize for classification only; preserve original contact spelling."""
    import unicodedata
    normalized = unicodedata.normalize('NFKC', text)
    rows = [row.strip() for row in normalized.splitlines() if row.strip()]
    if not rows:
        return False
    service = r'[A-Za-z][A-Za-z0-9_.-]{0,31}'
    known = r'(?:Twitter|X|Instagram|Discord|SNS|URL|Web|Website|E-?mail|Mail|メール|ツイッター)'
    # ASCII URL characters only: adjacent Japanese prose must not be swallowed.
    url = r"(?:https?://|www\.)[A-Za-z0-9][A-Za-z0-9._~:/?#@!$&'()*+,;=%-]*"
    account = r'(?:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|@[A-Za-z0-9_][A-Za-z0-9_.]{0,63})'
    pending = ''
    for row in rows:
        if pending:
            row = pending + row
            pending = ''
        if re.fullmatch('(?:' + service + '|' + known + r')\s*:', row, re.I):
            pending = row
            continue
        if len(row) > 2 and (row[0], row[-1]) in [('(', ')'), ('[', ']'), ('<', '>')]:
            row = row[1:-1].strip()
        if not (re.fullmatch(r'(?:' + service + r'\s*:\s*)?' + url, row, re.I)
                or re.fullmatch(r'(?:' + known + r'\s*:\s*)?(?:' + url + '|' + account + ')', row, re.I)):
            return False
    return not pending


def is_review_notation(text):
    """Conservative non-prose notation eligible for verbatim human review."""
    import unicodedata
    if is_contact_notation(text):
        return True
    value = unicodedata.normalize('NFKC', text).strip()
    if value in {'PDF', 'URL', 'SNS', 'NPC', 'PC', 'KP', 'GM', 'BGM', 'SE', 'TRPG', 'CoC'}:
        return True
    # A copyright marker, year and short Latin owner name; not legal prose.
    return bool(re.fullmatch(
        r'(?:Copyright\s+)?©\s*\d{4}(?:\s*[-–]\s*\d{4})?\s+[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+){0,3}', value))
