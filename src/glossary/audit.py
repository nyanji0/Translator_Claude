"""Independent audit of auto-extracted name/place glossary entries.

Extraction and forced application share one model, so a wrong proposed
spelling (e.g. ヒノキの湯 -> 기린의 욕탕) is applied everywhere and no
later stage can see it.  Here a different model (the second-pass model)
translates a context line *without* the glossary; if its rendering does
not contain the proposed target, the entry is flagged for review.  When
a katakana phonetic check also disagrees, the entry is demoted to
reference so it cannot pollute the document before a human confirms it.
"""
import hashlib
import json
import re

from src.glossary.loader import normalize_glossary
from src.glossary.prompts import contains_term

NAME_CATEGORIES = ('person', 'place', 'organization', 'name')
MAX_CALLS = 20

_KATAKANA = {
    'ア': '아', 'イ': '이', 'ウ': '우', 'エ': '에', 'オ': '오',
    'カ': '카', 'キ': '키', 'ク': '쿠', 'ケ': '케', 'コ': '코',
    'ガ': '가', 'ギ': '기', 'グ': '구', 'ゲ': '게', 'ゴ': '고',
    'サ': '사', 'シ': '시', 'ス': '스', 'セ': '세', 'ソ': '소',
    'ザ': '자', 'ジ': '지', 'ズ': '즈', 'ゼ': '제', 'ゾ': '조',
    'タ': '타', 'チ': '치', 'ツ': '츠', 'テ': '테', 'ト': '토',
    'ダ': '다', 'ヂ': '지', 'ヅ': '즈', 'デ': '데', 'ド': '도',
    'ナ': '나', 'ニ': '니', 'ヌ': '누', 'ネ': '네', 'ノ': '노',
    'ハ': '하', 'ヒ': '히', 'フ': '후', 'ヘ': '헤', 'ホ': '호',
    'バ': '바', 'ビ': '비', 'ブ': '부', 'ベ': '베', 'ボ': '보',
    'パ': '파', 'ピ': '피', 'プ': '푸', 'ペ': '페', 'ポ': '포',
    'マ': '마', 'ミ': '미', 'ム': '무', 'メ': '메', 'モ': '모',
    'ヤ': '야', 'ユ': '유', 'ヨ': '요',
    'ラ': '라', 'リ': '리', 'ル': '르', 'レ': '레', 'ロ': '로',
    'ワ': '와', 'ヰ': '이', 'ヱ': '에', 'ヲ': '오', 'ン': 'ㄴ',
    'ァ': '아', 'ィ': '이', 'ゥ': '우', 'ェ': '에', 'ォ': '오',
    'ャ': '야', 'ュ': '유', 'ョ': '요',
}
_SMALL_Y = {'ャ': 'ㅑ', 'ュ': 'ㅠ', 'ョ': 'ㅛ'}


def _compose(initial, vowel, final=''):
    initials = 'ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ'
    vowels = 'ㅏㅐㅑㅒㅓㅖㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ'
    finals = ['', 'ㄱ', 'ㄲ', 'ㄳ', 'ㄴ', 'ㄵ', 'ㄶ', 'ㄷ', 'ㄹ', 'ㄺ',
              'ㄻ', 'ㄼ', 'ㄽ', 'ㄾ', 'ㄿ', 'ㅀ', 'ㅁ', 'ㅂ', 'ㅄ', 'ㅅ',
              'ㅆ', 'ㅇ', 'ㅈ', 'ㅊ', 'ㅋ', 'ㅌ', 'ㅍ', 'ㅎ']
    return chr(0xAC00 + (initials.index(initial) * 21 + vowels.index(vowel)) * 28
               + finals.index(final))


def _decompose(syllable):
    code = ord(syllable) - 0xAC00
    initials = 'ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ'
    vowels = 'ㅏㅐㅑㅒㅓㅖㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ'
    return initials[code // 588], vowels[(code % 588) // 28]


def katakana_reading(run):
    """Rough Hangul transliteration of a katakana run, or '' if unsure."""
    out = []
    i = 0
    while i < len(run):
        ch = run[i]
        if ch == 'ッ':
            i += 1
            continue
        if ch == 'ー':
            i += 1
            continue
        hangul = _KATAKANA.get(ch)
        if hangul is None:
            return ''
        if hangul == 'ㄴ':
            if out:
                initial, vowel = _decompose(out[-1])
                out[-1] = _compose(initial, vowel, 'ㄴ')
            i += 1
            continue
        if i + 1 < len(run) and run[i + 1] in _SMALL_Y and len(hangul) == 1:
            initial, _ = _decompose(hangul)
            hangul = _compose(initial, _SMALL_Y[run[i + 1]])
            i += 1
        out.append(hangul)
        i += 1
    return ''.join(out)


def phonetic_mismatch(source, target):
    """True when a katakana part's expected reading is absent from target."""
    compact = re.sub(r'[\s·\-]', '', target)
    for run in re.findall(r'[ァ-ヶー]{2,}', source):
        reading = katakana_reading(run)
        if len(reading) >= 2 and reading not in compact:
            return reading
    return ''


def _compact(text):
    return re.sub(r'[\s·\-]', '', text or '')


def audit_glossary(document, text, translator, cancel, log, records):
    """Flag proposed name/place entries an independent model disagrees with."""
    document = normalize_glossary(document)
    targets = [e for e in document['glossary']
               if e.get('status') == 'proposed'
               and e.get('category') in NAME_CATEGORIES
               and e.get('source') and e.get('target')]
    # Frequent terms hurt most when wrong; audit them first.
    targets.sort(key=lambda e: -text.count(e['source']))
    calls = 0
    for entry in targets:
        context = [line.strip() for line in text.splitlines()
                   if contains_term(line, entry['source'])][:1]
        if not context:
            continue
        key = hashlib.sha256(json.dumps(
            [entry['source'], entry['target'], translator.model, 'audit-v1'],
            ensure_ascii=False).encode()).hexdigest()
        record = records.get(key)
        if record is None:
            if calls >= MAX_CALLS:
                continue
            calls += 1
            cancel()
            record = {'source': entry['source'], 'target': entry['target'],
                      'context': context[0][:300], 'status': 'unchecked',
                      'independent': ''}
            try:
                from src.second_pass import build_prompt
                log('[정보] 용어집 감사: ' + entry['source'])
                raw = translator.translate(
                    build_prompt(context[0][:300], []),
                    progress_callback=lambda _: cancel())
                cancel()
                record['independent'] = (raw or '').strip()[:300]
                record['status'] = ('consistent'
                                    if _compact(entry['target']) in _compact(raw)
                                    else 'conflict')
            except Exception as exc:  # audit must never block translation
                cancel()
                record['error'] = str(exc)
            records[key] = record
        if record['status'] != 'conflict':
            continue
        reading = phonetic_mismatch(entry['source'], entry['target'])
        demoted = bool(reading)
        if demoted:
            entry['application_mode'] = 'reference'
        item = {'source': entry['source'], 'kind': 'glossary_audit',
                'candidate': '',
                'reason': ('독립 번역과 표기가 다릅니다: ' + record['independent']
                           + (f' / 가타카나 기대 음차 {reading}' if reading else '')
                           + (' / 확인 전까지 참고용으로 강등' if demoted else ''))}
        if item not in document['needs_review']:
            document['needs_review'].append(item)
        document['metadata']['review_required'] = True
    return document
