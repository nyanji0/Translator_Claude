"""Recognize SAN check notation without treating surrounding prose as notation."""
import re
import unicodedata

# Fullwidth forms are matched without normalizing the preserved numeric payload.
LABEL = r'(?<![A-Za-zＡ-Ｚａ-ｚ])(?:[SsＳｓ][AaＡａ][NnＮｎ][CcＣｃ])(?![A-Za-zＡ-Ｚａ-ｚ])'
VALUE = r'[0-9０-９]+(?:[dDｄＤ][0-9０-９]+)?(?:[+＋−-][0-9０-９]+)?'
PATTERN = re.compile(LABEL + rf'(?:[ \t]*(?:[:：][ \t]*)?(?:[(（][ \t]*)?{VALUE}[ \t]*[/／][ \t]*{VALUE}[)）]?)?')

def canonical(match, label='SANc'):
    return re.sub(LABEL, lambda _:label, match, count=1)

def standalone(text):
    text=text.strip()
    pairs={'<':'>','＜':'＞','〈':'〉','《':'》','(' : ')','（':'）','[':']'}
    if text and text[0] in pairs and text.endswith(pairs[text[0]]):
        text=text[1:-1].strip()
    return PATTERN.fullmatch(text) is not None
