"""Explicit language routing, including preservation of non-source prose."""
import re
import unicodedata

LANGUAGES={'ko':'한국어','ja':'일본어','en':'영어','auto':'자동 감지'}
NAMES={'ko':'Korean','ja':'Japanese','en':'English','auto':'the detected source language'}

def detected(text):
    text=unicodedata.normalize('NFKC',text)
    if re.search(r'[\u3040-\u30ff]',text):return 'ja'
    if re.search(r'[가-힣]',text):return 'ko'
    if re.search(r'[\u3400-\u9fff]',text):return 'ja'
    if re.search(r'[A-Za-z]',text):return 'en'
    return None

def preserve(text,source,target):
    language=detected(text)
    return language is None or language==target or (source!='auto' and language!=source)

def korean_checks(element):
    return not element.metadata.get('language_preserved') and element.metadata.get('target_language','ko')=='ko'

def protected_lines(text,source,target):
    if source=='auto':return []
    return [line for line in text.splitlines() if detected(line) and preserve(line,source,target)]

def keeps_protected(element,before,after):
    lines=protected_lines(element.source_content or element.content,
        element.metadata.get('source_language','auto'),element.metadata.get('target_language','ko'))
    return all(after.count(line)>=before.count(line) for line in lines)
