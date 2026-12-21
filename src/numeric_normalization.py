"""Comparison-only numeric notation; never rewrites saved translations."""
import re


def _kanji_number(value):
    digits = dict(zip('〇零一二三四五六七八九', [0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9]))
    if not any(c in value for c in '十百千万億'):
        return int(''.join(str(digits.get(c, c)) for c in value))
    total = section = current = 0
    for c in value:
        if c.isascii() and c.isdigit():
            current = current * 10 + int(c)
        elif c in digits:
            current = digits[c]
        elif c in '十百千':
            section += (current or 1) * {'十':10, '百':100, '千':1000}[c]
            current = 0
        else:
            total += (section + current or 1) * {'万':10000, '億':100000000}[c]
            section = current = 0
    return total + section + current


def normalize_quantities(text):
    # Only explicit ordinal contexts accept ambiguous ASCII Roman letters.
    roman = {(("", "X", "XX", "XXX", "XL", "L", "LX", "LXX", "LXXX", "XC")[n // 10]
              + ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX")[n % 10]): str(n)
             for n in range(1, 100)}
    def ordinal(match):
        return match[1] + roman.get(match[2].upper(), match[2])
    text = re.sub(r'((?i:chapter|part|volume|vol\.|episode|act|section)\s+)([IVXLCivxlc]+)\b', ordinal, text)
    text = re.sub(r'(第\s*)([IVXLCivxlc]+)(?=\s*[章部巻節回])', ordinal, text)
    text = re.sub(r'(?m)^([ \t]*)([IVXLCivxlc]+)(?=[.)、][ \t]+\S)', ordinal, text)
    text = re.sub(r'(?m)([^\n]+[ \t]+)([IVXLC]{2,})(?=[ \t]*[)」』】]?\s*$)', ordinal, text)
    text = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', text)
    # Zero written as a word is numeric only in an evidenced value/count context.
    # Never turn names such as ゼロ or ゼロス into an allowed numeric value globally.
    stats = r'(?:STR|CON|POW|DEX|APP|SIZ|INT|EDU|HP|MP|SAN)'
    text = re.sub(r'(?<![A-Za-z_])(' + stats + r')\s*(?:を|が|は|를|을|이|가|는|은|[:=])?\s*'
                  r'(?:ゼロ|零|제로|영|zero)(?![A-Za-zァ-ヺ가-힣])', r'\1 0', text, flags=re.I)
    text = re.sub(r'(?<![ァ-ヺ가-힣A-Za-z])(?:ゼロ|zero)(?=\s*(?:人|回|個|点|円|分|秒|명|회|개|점|엔|분|초|points?\b))',
                  '0', text, flags=re.I)
    # Only quantified kanji, never names such as 一ノ瀬 or classes such as 一流.
    text = re.sub(r'(?<![〇零一二三四五六七八九十百千万億\d])([〇零一二三四五六七八九十百千万億\d]+)(?=\s*(?:人|名|回|個|点|円|時間|分|秒|時|日|月|年|명|회|개|점|엔|시간|분|초|시|일|월|년))',
                  lambda m: str(_kanji_number(m[1])) if not m[1].isascii() else m[1], text)
    english = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10}
    text = re.sub(r'\b(one|two|three|four|five|six|seven|eight|nine|ten)(?=\s+(?:days?|hours?|minutes?|people|times?)\b)',
                  lambda m: str(english[m[1].lower()]), text, flags=re.I)
    # Duration and clock time deliberately use different representations.
    text = re.sub(r'(\d+)\s*(?:時間|시간)\s*(?:半|반)', lambda m: f'{int(m[1])*60+30}분', text)
    text = re.sub(r'(\d+)\s*(?:時間|시간|hours?)\s*(?:(\d+)\s*(?:分|분|minutes?))?',
                  lambda m: f'{int(m[1])*60+int(m[2] or 0)}분', text, flags=re.I)
    text = re.sub(r'(\d{1,2})\s*(?:時|시)\s*(?:半|반)', r'\1시30분', text)
    text = re.sub(r'(?<!\d)(\d{1,2}):(\d{2})(?!\d)', r'\1시\2분', text)
    for old, new in [('minutes?', '분'), ('days?', '일')]:
        text = re.sub(r'(\d+)\s*' + old + r'\b', r'\1' + new, text, flags=re.I)
    text = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', text)
    return text


def numeric_structure_issues(source, target):
    issues = []
    dice = lambda s: {re.sub(r'\s+', '', m).upper() for m in
        re.findall(r'(?<![A-Za-z])\d+\s*[dD]\s*\d+(?:\s*[+−-]\s*\d+)?', s)}
    if dice(target) - dice(source):
        issues.append('주사위 식이 변경되거나 추가되었습니다.')
    units = {'人':'명','名':'명','명':'명','回':'회','회':'회','個':'개','개':'개',
             '円':'엔','엔':'엔','月':'월','월':'월','日':'일','일':'일',
             '時':'시','시':'시','分':'분','분':'분','秒':'초','초':'초'}
    def quantities(s):
        return {(number, units[unit]) for number, unit in re.findall(
            r'(\d+(?:\.\d+)?)\s*(' + '|'.join(units) + r')(?![間간])', s)}
    a, b = quantities(source), quantities(target)
    if a and b - a:
        issues.append('수량의 값·단위 또는 날짜·시간의 연결이 달라졌습니다: ' +
                      ', '.join(n + u for n, u in sorted(b - a)))
    return issues
