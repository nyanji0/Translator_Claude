"""Deterministic checks before terminology is sent to a model."""
import re
import unicodedata
from src.glossary.loader import normalize_glossary


def exact_original_annotation(entry):
    """Permit only a Korean target followed by its exact source in parentheses."""
    match = re.fullmatch(r'([가-힣][가-힣\s·-]*)\s*(?:\(([^()]+)\)|（([^（）]+)）)', entry['target'])
    return bool(match and (match.group(2) or match.group(3)) == entry['source'])


def mask_original_annotations(glossary, source, text):
    from src.glossary.prompts import GlossaryPromptBuilder
    for entry in GlossaryPromptBuilder().relevant_entries(glossary, source or ''):
        if exact_original_annotation(entry):
            text = text.replace(entry['target'], ' ')
    return text


def preflight(glossary):
    data = normalize_glossary(glossary)
    issues = []
    owners = {}
    for entry in data['glossary']:
        for term in [entry['source'], *entry['aliases']]:
            owners.setdefault(unicodedata.normalize('NFKC', term).casefold(), []).append(entry)
    for entry in data['glossary']:
        reasons = []
        if any(unicodedata.category(c) in ('Cc', 'Cf') for c in entry['target']):
            reasons.append('번역어에 제어 문자 또는 보이지 않는 문자가 있습니다.')
        if re.search(r'[\u3041-\u3096\u30a1-\u30fa\u3400-\u9fff]', entry['target']) and not entry.get('allow_original') and not exact_original_annotation(entry):
            reasons.append('번역어에 일본어·한자가 있습니다. 수정하거나 의도한 원어 유지인지 확인하세요.')
        if any(len({e['target'] for e in owners[unicodedata.normalize('NFKC', term).casefold()]}) > 1
               for term in [entry['source'], *entry['aliases']]):
            reasons.append('동일 원어·별칭에 서로 다른 번역어가 지정되었습니다.')
        if reasons:
            issues.append({'source': entry['source'], 'target': entry['target'],
                           'kind': 'glossary_preflight', 'reason': ' / '.join(reasons)})
    return issues
