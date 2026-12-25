"""Hy-MT3 independent second translation in shadow mode (Phase A).

The second pass never changes the final translation. It re-translates every
region independently and records where the two translations disagree, so the
precision of disagreement detection can be measured before any automatic
correction (Phase B) is connected.
"""
import hashlib
import json
import re
import time
from difflib import SequenceMatcher
from pathlib import Path

from src.models import ElementType

PROMPT_VERSION = 1
OPTIONS = {
    'num_ctx': 8192, 'num_predict': 4096, 'temperature': 0.7,
    'top_p': 0.6, 'top_k': 20, 'repeat_penalty': 1.05, 'seed': 20251225,
}
RULES = (
    'Use consistent Korean plain written style (~다) for narration, while preserving '
    'the tone and speech level of dialogue. Preserve numbers, dice notation, '
    'conditions, exceptions, negation, and the distinction between prohibition, '
    'inability, obligation, and permission. Preserve headings, list markers, line '
    'breaks, placeholders, and emphasis. Do not add explanations, examples, or facts.'
)
MAX_SOURCE_CHARS = 1200


def write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def build_prompt(source, glossary_entries):
    tasks = [RULES]
    terms = '; '.join(f"{e['source']} => {e['target']}" for e in glossary_entries
                      if e.get('source') and e['source'] in source)
    if terms:
        tasks.append(f'Use these terminology mappings exactly: {terms}.')
    numbered = '\n'.join(f'{i}. {t}' for i, t in enumerate(tasks, 1))
    prompt = (f'[Source Text]\n{source}\n\n[Translation Tasks]\n{numbered}\n'
              f'{len(tasks) + 1}. Translate the [Source Text] into Korean. '
              'Output only the translation.')
    return {'messages': [{'role': 'user', 'content': prompt}]}


def _numbers(text):
    return sorted(re.findall(r'\d+(?:\.\d+)?[dD]\d+|\d+(?:\.\d+)?%?', text or ''))


def _polite(text):
    return bool(re.search(r'(입니다|합니다|됩니다|습니다|세요|해요|이에요|예요|어요|아요)[.!?…」』"\s]*$', (text or '').strip(), re.M))


def _sentence_count(text):
    # Ignore terminal punctuation/quotes and repeated marks: a fragment that
    # gains a final period in one translation is not a sentence difference.
    # (Onsen test 2026-12-25: 11 sentence-count candidates were all this noise.)
    cleaned = (text or '').strip().rstrip('.!?…。！？」』"\'’”)] ')
    cleaned = re.sub(r'([.!?。！？])\1+', r'\1', cleaned)
    return len(re.findall(r'[.!?。！？]', cleaned))


def diff_signals(source, first, second, glossary_entries):
    signals = []
    similarity = SequenceMatcher(None, first or '', second or '').ratio()
    if _numbers(first) != _numbers(second):
        signals.append('숫자·주사위 차이')
    for e in glossary_entries:
        if e.get('source') and e['source'] in source:
            in_first = e['target'] in (first or '')
            in_second = e['target'] in (second or '')
            if in_first != in_second:
                signals.append(f"용어집 표기 차이: {e['source']} => {e['target']}")
    if _sentence_count(first) != _sentence_count(second):
        signals.append('문장 수 차이')
    if (first or '').count('\n') != (second or '').count('\n'):
        signals.append('줄 수 차이')
    # Polite/plain mismatch alone is mostly style noise; only flag it when the
    # texts also diverge substantially.
    if _polite(first) != _polite(second) and similarity < 0.80:
        signals.append('존댓말 여부 차이')
    if similarity < 0.55:
        signals.append('유사도 낮음')
    return signals, round(similarity, 4)


def _signature(source, glossary_entries, model):
    payload = json.dumps({
        'source': source, 'model': model, 'options': OPTIONS,
        'prompt_version': PROMPT_VERSION,
        'glossary': sorted((e.get('source', ''), e.get('target', '')) for e in glossary_entries),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _units(elements, translations):
    rows = [e for e in elements if e.element_type != ElementType.IMAGE
             and e.element_id in translations and (e.source_content or e.content or '').strip()]
    units, seen = [], set()
    for el in rows:
        if el.element_id in seen:
            continue
        group_id = el.metadata.get('paragraph_group_id')
        members = [e for e in rows if group_id and e.metadata.get('paragraph_group_id') == group_id] or [el]
        # Split oversized groups at member boundaries.
        chunk, size = [], 0
        for member in members:
            text = member.source_content or member.content
            if chunk and size + len(text) > MAX_SOURCE_CHARS:
                units.append(chunk); chunk, size = [], 0
            chunk.append(member); size += len(text)
        if chunk:
            units.append(chunk)
        seen.update(e.element_id for e in members)
    return units


def run_shadow(elements, translations, folder, model, glossary_entries, cancel, log,
               translator_factory=None):
    """Re-translate independently and save disagreement candidates. Never mutates translations."""
    if not model:
        return None
    folder = Path(folder)
    cache_path = folder / 'second_pass_cache.json'
    try:
        cache = json.loads(cache_path.read_text(encoding='utf-8')) if cache_path.exists() else {}
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    if translator_factory is None:
        from src.translator import OllamaTranslator
        translator_factory = lambda: OllamaTranslator(model=model, options=dict(OPTIONS))
    translator = translator_factory()
    translator.keep_alive = '10m'
    if hasattr(translator, 'cancel_check'):
        translator.cancel_check = cancel
    records, candidates, failures = [], 0, 0
    started = time.monotonic()
    try:
        for members in _units(elements, translations):
            cancel()
            source = '\n'.join(e.source_content or e.content for e in members)
            first = '\n'.join(translations[e.element_id] for e in members)
            signature = _signature(source, glossary_entries, model)
            cached = cache.get(signature)
            if isinstance(cached, dict) and isinstance(cached.get('second'), str):
                second, elapsed, from_cache = cached['second'], 0.0, True
            else:
                tick = time.monotonic()
                try:
                    second = translator.translate(build_prompt(source, glossary_entries)).strip()
                except Exception as exc:  # shadow failures must not block translation
                    if type(exc).__name__ == 'TranslationCancelled':
                        raise
                    failures += 1
                    records.append({'element_ids': [e.element_id for e in members],
                                    'source': source, 'first': first, 'second': None,
                                    'signals': ['2차 번역 실패'], 'similarity': None,
                                    'error': f'{type(exc).__name__}: {exc}', 'cached': False})
                    continue
                elapsed, from_cache = round(time.monotonic() - tick, 3), False
                cache[signature] = {'second': second}
                write_json_atomic(cache_path, cache)
            signals, similarity = diff_signals(source, first, second, glossary_entries)
            if signals:
                candidates += 1
            records.append({'element_ids': [e.element_id for e in members], 'source': source,
                            'first': first, 'second': second, 'signals': signals,
                            'similarity': similarity, 'elapsed_seconds': elapsed,
                            'cached': from_cache})
    finally:
        try:
            translator.keep_alive = 0
        except Exception:
            pass
    result = {'model': model, 'prompt_version': PROMPT_VERSION, 'units': len(records),
              'candidates': candidates, 'failures': failures,
              'elapsed_seconds': round(time.monotonic() - started, 3), 'records': records}
    write_json_atomic(folder / 'second_pass_shadow.json', result)
    log(f"[정보] 2차 대조 번역(그림자) 완료: 단위 {len(records)}개 · 차이 후보 {candidates}개 · 실패 {failures}개")
    return result
