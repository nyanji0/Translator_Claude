"""CLI entry points for extracting a series glossary and translating episodes."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from src.glossary.extractor import GlossaryExtractor
from src.glossary.loader import GlossaryLoader, save_document
from src.glossary.merger import GlossaryMerger
from src.glossary_manager import GlossaryManager
from src.models import ElementType
from src.parser import DocParser
from src.translator_engine import TranslationEngine


def run_glossary(input_path, output_path=None, update=False, name=None, model=None):
    source = Path(input_path).resolve()
    config = json.loads(Path('config.json').read_text(encoding='utf-8')) if Path('config.json').exists() else {}
    model = model or config.get('glossary_model', config.get('translation_model', 'llama3'))
    if update and (not output_path or not Path(output_path).is_file()):
        raise ValueError('--update에는 기존 용어집의 --output 경로가 필요합니다.')
    if output_path and Path(output_path).exists() and not update:
        raise FileExistsError('기존 용어집은 덮어쓰지 않습니다. 병합하려면 --update를 지정하세요.')
    elements = DocParser().parse_to_elements(str(source), extract_images=False)
    text = '\n\n'.join(e.content for e in elements if e.element_type != ElementType.IMAGE)
    data = GlossaryExtractor(model).extract_terms(text, log_callback=print)
    data['series_name'] = name or source.stem
    with source.open('rb') as stream:
        fingerprint = hashlib.file_digest(stream, 'sha256').hexdigest()
    data['metadata'].update(source_document=str(source), source_sha256=fingerprint, extraction_model=model)
    if update:
        data = GlossaryMerger(GlossaryLoader().load(output_path)).merge(data)
    if output_path:
        result = save_document(output_path, data, exclusive=not update)
    else:
        result = GlossaryManager().save_new(name or source.stem, data)
    print(f'용어집 저장 완료: {result}')
    return result


def run_translate(input_path, output_dir, glossary_path=None, no_glossary=False,
                  glossary_name=None, model='llama3', glossary_model=None):
    engine = TranslationEngine(ollama_model=model, glossary_path=glossary_path,
        glossary_name=glossary_name, glossary_model=glossary_model, auto_glossary=not no_glossary)
    return engine.translate_document(input_path, output_dir=output_dir)


def main():
    parser = argparse.ArgumentParser(description='TRPG 시리즈 번역 및 용어집')
    subparsers = parser.add_subparsers(dest='command', required=True)
    glossary = subparsers.add_parser('glossary', help='용어집 우선 추출 및 저장')
    glossary.add_argument('input')
    glossary.add_argument('--output', default=None)
    glossary.add_argument('--name', default=None, help='시리즈 용어집 이름')
    glossary.add_argument('--model', default=None)
    glossary.add_argument('--update', action='store_true')
    translate = subparsers.add_parser('translate')
    translate.add_argument('input')
    translate.add_argument('--output', default='outputs')
    group = translate.add_mutually_exclusive_group()
    group.add_argument('--glossary', default=None)
    group.add_argument('--no-glossary', action='store_true', help='명시적으로 용어집 없이 번역')
    translate.add_argument('--glossary-name', default=None)
    translate.add_argument('--model', default='llama3')
    translate.add_argument('--glossary-model', default=None)
    args = parser.parse_args()
    try:
        if args.command == 'glossary':
            run_glossary(args.input, args.output, args.update, args.name, args.model)
        else:
            run_translate(args.input, args.output, args.glossary, args.no_glossary,
                          args.glossary_name, args.model, args.glossary_model)
        return 0
    except Exception as exc:
        print(f'작업 실패: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
