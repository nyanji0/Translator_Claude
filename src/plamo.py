"""PLaMo Translate chat-template settings, separate from source text."""
import re

def is_plamo(model):
    return re.search(r'plamo[-_]?3[-_]?translate', model.lower()) is not None

def translation_request(source, entries=(), context=None, target_lang='ko'):
    if target_lang not in ('ko','ja','en'):raise ValueError('지원하지 않는 출력 언어입니다.')
    settings=['[plamo-translate]', f'target_lang={target_lang}']
    for entry in entries:
        for term in [entry['source'], *entry.get('aliases', [])]:
            if term not in source: continue
            target=entry['target']
            if any(c in term+target for c in '\r\n') or '=>' in term or '=>' in target:
                raise ValueError('PLaMo 용어집 항목에는 줄바꿈이나 =>를 사용할 수 없습니다.')
            settings.append(f'glossary={term} => {target}')
    for token in re.findall(r'TRPGSANCLOCK[A-Z]+END',source):
        settings.append(f'glossary={token} => {token}')
    if context:
        settings.extend(['---', str(context)])
    return {'messages':[{'role':'system','content':'\n'.join(settings)},
                        {'role':'user','content':source}]}
