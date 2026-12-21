import re
import unicodedata
import json
from functools import lru_cache
from copy import deepcopy
from src.glossary.loader import normalize_glossary
from src.glossary.preflight import preflight


@lru_cache(maxsize=4096)
def _term_pattern(term):
    term = unicodedata.normalize('NFC', term)
    # Do not match Ann in Anna or STR in STREET. CJK suffix particles are allowed.
    left = r'(?<![A-Za-z0-9_])' if term and term[0].isascii() and term[0].isalnum() else ''
    right = r'(?![A-Za-z0-9_])' if term and term[-1].isascii() and term[-1].isalnum() else ''
    # Only permit PDF line breaks *inside* a Japanese term. Do not remove normal
    # spaces, punctuation, page numbers, or arbitrary paragraph contents.
    japanese = lambda c: bool(re.fullmatch(r'[\u3041-\u3096\u30a1-\u30fa\u30fc\u3400-\u9fff]', c))
    pattern = ''
    for index, char in enumerate(term):
        if index and japanese(term[index - 1]) and japanese(char):
            pattern += r'(?:[ \t]*\r?\n[ \t]*(?:\r?\n[ \t]*)?)?'
        pattern += re.escape(char)
    return left + pattern + right


def contains_term(text, term, *, case_sensitive=False):
    return bool(term and re.search(_term_pattern(term), unicodedata.normalize('NFC', text),
                                  0 if case_sensitive else re.IGNORECASE))


def scope_matches(entry, text):
    include = [s.strip() for s in entry.get('scope_include', '').split(',') if s.strip()]
    exclude = [s.strip() for s in entry.get('scope_exclude', '').split(',') if s.strip()]
    return (not include or any(contains_term(text, s) for s in include)) and not any(contains_term(text, s) for s in exclude)


def count_terms(text, terms):
    # One occurrence even when an alias overlaps the canonical name.
    terms = sorted(set(terms), key=len, reverse=True)
    # A name followed by its known kana reading is one mention, not two.
    readings = [t for t in terms if re.fullmatch(r'[\u3041-\u3096\u30a1-\u30faー]+', t)]
    patterns = [_term_pattern(term) + r'\s*[（(]\s*' + _term_pattern(reading) + r'\s*[）)]'
                for term in terms for reading in readings if term != reading]
    patterns += [_term_pattern(term) for term in terms if term]
    return len(list(re.finditer('|'.join(patterns), unicodedata.normalize('NFC', text), re.IGNORECASE))) if patterns else 0



class GlossaryPromptBuilder:
    def entry_source(self, entries, entry, text):
        own = [entry['source'], *entry['aliases']]
        longer = [term for other in entries if other is not entry
                  for term in [other['source'], *other['aliases']]
                  if any(len(term) > len(t) and t.casefold() in term.casefold() for t in own)]
        for term in sorted(set(longer), key=len, reverse=True):
            text = re.sub(_term_pattern(term), ' ', text, flags=re.IGNORECASE)
        return text

    def relevant_entries(self, glossary, text, *, include_reference=False):
        # Contents, not object identity: edits to a loaded glossary invalidate this cache.
        fingerprint = json.dumps(glossary or {}, ensure_ascii=False, sort_keys=True)
        if getattr(self, '_prepared_fingerprint', None) != fingerprint:
            data = normalize_glossary(glossary or {})
            blocked = {item['source'] for item in preflight(data)}
            blocked.update(data['metadata'].get('preflight_excluded', []))
            self._prepared_entries = [e for e in data['glossary'] if e['source'] not in blocked]
            self._prepared_fingerprint = fingerprint
        active = [entry for entry in self._prepared_entries if scope_matches(entry, text)
                  and (include_reference or entry.get('application_mode') != 'reference')]
        # Shadowing is expensive; only examine entries actually occurring in this region.
        candidates = [entry for entry in active if any(contains_term(text, term)
                      for term in [entry['source'], *entry['aliases']])]
        return deepcopy([entry for entry in candidates
                if any(contains_term(
                    self.entry_source(active, entry, text), term)
                    for term in [entry['source'], *entry['aliases']])])

    def build(self, glossary, chunk_text, *, include_notes=True):
        lines = []
        for entry in self.relevant_entries(glossary, chunk_text, include_reference=True):
            line = f"{entry['source']} -> {entry['target']}"
            if entry.get('application_mode') == 'reference':
                line = '[REFERENCE ONLY; choose wording by context, not mandatory] ' + line
            if entry['aliases']:
                line += ' (aliases: ' + ', '.join(entry['aliases']) + ')'
            if include_notes and entry['translation_note']:
                line += ' | ' + entry['translation_note']
            if entry.get('scope_include'):
                line += ' | Apply only in the source region containing: ' + entry['scope_include']
            if entry.get('scope_exclude'):
                line += ' | Never apply in the source region containing: ' + entry['scope_exclude']
            lines.append(line)
        return '\n'.join(lines)

    def check(self, glossary, elements):
        warnings = []
        for element in elements:
            if element.translation_status != 'translated':
                continue
            source = element.source_content or ''
            translated = re.sub(r'\s+', '', unicodedata.normalize('NFKC', element.content)).casefold()
            entries = self.relevant_entries(glossary, source)
            for entry in entries:
                target = re.sub(r'\s+', '', unicodedata.normalize('NFKC', entry['target'])).casefold()
                proper_name = entry.get('category') in ('person', 'place', 'organization', 'name')
                source_terms = sorted(set([entry['source'], *entry['aliases']]), key=len, reverse=True)
                occurrence_count = count_terms(self.entry_source(entries, entry, source), source_terms)
                inconsistent_count = target in translated and translated.count(target) < occurrence_count
                if target not in translated or inconsistent_count:
                    base = re.sub(r'\s*[（(][^()（）]*[)）]\s*$', '', entry['target']).strip()
                    explanation_only = (base != entry['target'] and bool(base) and
                        re.sub(r'\s+', '', base).casefold() in translated)
                    warnings.append({'page': element.page_num + 1, 'element_id': element.element_id,
                        'source': entry['source'], 'target': entry['target'],
                        'source_text': source, 'translated_text': element.content,
                        'kind': (('name_count_review' if proper_name else 'term_count_review') if inconsistent_count else
                                 'target_annotation' if explanation_only else 'target_missing'),
                        'reason': (('고유명사' if proper_name else '지정 용어') + ' 표기 횟수 확인: ' + entry['source'] + ' → ' + entry['target'] +
                                   ' · 문장 결합·대명사 사용 또는 다른 표기 혼용 여부를 확인하세요.' if inconsistent_count else
                                   '번역어 본체는 반영됐지만 괄호 부분이 없습니다. 설명이라면 용어집의 번역 참고란으로 옮겨 주세요.'
                                   if explanation_only and not inconsistent_count else
                                   ('고유명사 번역 불일치: ' + entry['source'] + ' → ' + entry['target']
                                    if entry.get('category') in ('person', 'place', 'organization', 'name') else
                                    '지정 번역어가 결과에 보이지 않습니다. 문맥·활용형을 확인하세요.'))})
        return warnings
