"""Repeatable local-model evaluation: python -m src.quality_evaluation --help."""
import argparse
import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from src.exporter import write_json_atomic
from src.translation_guard import addition_issues
from src.residual_review import residue, clean_controls


def assess(case, text):
    failures = []
    if not isinstance(text, str) or not text.strip():
        return ['empty']
    if clean_controls(text) != text:
        failures.append('control_characters')
    if residue(text):
        failures.append('japanese_residue')
    for choices in case.get('required_any', []):
        if not any(choice in text for choice in choices):
            failures.append('required:' + '|'.join(choices))
    for phrase in case.get('forbidden', []):
        if phrase in text:
            failures.append('forbidden:' + phrase)
    failures.extend(addition_issues(case['source'], text, case.get('context'),
                                   case.get('glossary', {}).values()))
    return failures


def evaluate(corpus, translate):
    results = []
    for case in corpus['cases']:
        start = time.monotonic()
        try:
            text = translate(case)
            row = {'id': case['id'], 'category': case['category'], 'source': case['source'],
                   'translation': text, 'failures': assess(case, text)}
        except Exception as exc:
            row = {'id': case['id'], 'category': case['category'], 'source': case['source'],
                   'translation': '', 'failures': ['execution_error'], 'error': str(exc)}
        row['seconds'] = round(time.monotonic() - start, 3)
        results.append(row)
    digest = hashlib.sha256(json.dumps(corpus, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {'corpus_sha256': digest, 'total': len(results),
            'passed': sum(not r['failures'] for r in results),
            'failed_categories': dict(Counter(r['category'] for r in results if r['failures'])),
            'results': results,
            'limitation': '표현 조건과 구조 검사 결과입니다. 의미 정확성 전체에 대한 자동 판정이 아닙니다.'}


def compare(report, baseline):
    if report['corpus_sha256'] != baseline.get('corpus_sha256'):
        return {'comparable': False, 'reason': '평가 원문 또는 기준이 다릅니다.'}
    old = {r['id']: r for r in baseline['results']}
    return {'comparable': True,
            'regressions': [r['id'] for r in report['results'] if r['failures'] and not old[r['id']]['failures']],
            'improvements': [r['id'] for r in report['results'] if not r['failures'] and old[r['id']]['failures']]}


def main():
    parser = argparse.ArgumentParser(description='로컬 번역 품질 평가 (실제 호출 또는 저장 응답 평가)')
    parser.add_argument('--corpus', type=Path, default=Path(__file__).resolve().parents[1]/'tested/quality_cases.json')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--model')
    mode.add_argument('--responses', type=Path, help='사례 ID: 번역문 JSON')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    args = parser.parse_args()
    corpus = json.loads(args.corpus.read_text(encoding='utf-8'))
    if not corpus.get('cases') or len({c['id'] for c in corpus['cases']}) != len(corpus['cases']):
        parser.error('평가 사례는 비어 있지 않고 ID가 고유해야 합니다.')
    if args.model:
        from src.translator_engine import TranslationEngine
        from src.models import ParsedElement, ElementType
        from src.glossary.loader import normalize_glossary
        engine = TranslationEngine(ollama_model=args.model, auto_glossary=False)
        import requests
        try:
            status = requests.get(engine.translator.tags_url, timeout=(5, 10))
            status.raise_for_status()
            names = {item['name'] for item in status.json().get('models', [])}
            if args.model not in names and args.model + ':latest' not in names:
                parser.error('설치되지 않은 모델입니다: ' + args.model)
        except (requests.RequestException, ValueError) as exc:
            parser.error('Ollama 연결을 확인하세요: ' + str(exc))
        def translate(case):
            engine.glossary_data = normalize_glossary(case.get('glossary', {}))
            element = ParsedElement(case['source'], ElementType.TEXT, element_id=case['id'],
                                    metadata={'translation_context': case.get('context', {})})
            return engine._translate_batch([element], '')[case['id']]
    else:
        responses = json.loads(args.responses.read_text(encoding='utf-8'))
        translate = lambda case: responses[case['id']]
    report = evaluate(corpus, translate)
    report['mode'] = 'live_model' if args.model else 'saved_responses'
    report['model'] = args.model
    if args.model:
        report.update(options=engine.translator.options, pipeline_version=engine.PIPELINE_VERSION)
    if args.baseline:
        report['comparison'] = compare(report, json.loads(args.baseline.read_text(encoding='utf-8')))
    write_json_atomic(args.output, report)
    lines = ['# 번역 품질 평가', '', f"통과 {report['passed']}/{report['total']}", '', report['limitation'], '']
    lines.extend(f"- {r['id']}: " + ('통과' if not r['failures'] else ', '.join(r['failures'])) for r in report['results'])
    args.output.with_suffix('.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('total', 'passed', 'failed_categories')}, ensure_ascii=False))
    return 0 if report['passed'] == report['total'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
