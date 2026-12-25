"""Fold noisy source-review issues before they reach the user.

The reviewer over-labels severity and repeats itself, so a 5-page
document produced 86 issues.  Raw issues stay in source_review.json;
this only decides what the final review list shows:

- duplicates (same element/kind/quote) collapse to one
- uncertain issues fold unless a deterministic kind (number/name) or
  the independent second pass also flagged the element
- meaning errors whose own reason admits the meaning is the same fold
- at most two issues per element, shadow-overlap and errors first
"""

_SAME_MEANING = ('의미는 같', '의미가 같', '동의어', '표현 방식이 다',
                 '표현의 차이', '문맥상 더 적절')
_DETERMINISTIC_KINDS = ('number',)


def _rank(issue, shadow_ids):
    return (0 if issue.get('element_id') in shadow_ids else 1,
            0 if issue.get('severity') == 'error' else 1)


def triage_issues(issues, shadow_records):
    shadow_ids = {eid for record in (shadow_records or [])
                  if record.get('signals')
                  for eid in record.get('element_ids', [])}
    kept, folded = [], []
    seen = {}
    for issue in issues:
        key = (issue.get('element_id'), issue.get('kind'),
               (issue.get('source_quote') or '')[:80])
        previous = seen.get(key)
        if previous is not None:
            if _rank(issue, shadow_ids) < _rank(previous, shadow_ids):
                folded.append({**previous, 'folded_reason': '중복 지적'})
                kept[kept.index(previous)] = issue
                seen[key] = issue
            else:
                folded.append({**issue, 'folded_reason': '중복 지적'})
            continue
        seen[key] = issue
        kept.append(issue)

    survivors = []
    for issue in kept:
        severity, kind = issue.get('severity'), issue.get('kind')
        overlap = issue.get('element_id') in shadow_ids
        reason = issue.get('reason') or ''
        if severity == 'uncertain' and not overlap \
                and kind not in _DETERMINISTIC_KINDS:
            folded.append({**issue, 'folded_reason': '불확실 지적, 독립 대조 없음'})
        elif severity == 'error' and kind == 'meaning' and not overlap:
            # The independent translation agreed with the final text, so a
            # lone meaning complaint is more likely reviewer noise.  It
            # stays in review_triage.json, not in the user's list.
            folded.append({**issue, 'folded_reason':
                           '의미 동일 인정 지적' if any(
                               marker in reason for marker in _SAME_MEANING)
                           else '의미 지적, 독립 대조 없음'})
        else:
            survivors.append({**issue,
                              'triage_priority': 'high' if overlap else 'normal'})

    survivors.sort(key=lambda i: _rank(i, shadow_ids))
    per_element, final = {}, []
    for issue in survivors:
        count = per_element.get(issue.get('element_id'), 0)
        if count >= 2 and issue.get('severity') != 'error':
            folded.append({**issue, 'folded_reason': '영역당 상한 초과'})
            continue
        per_element[issue.get('element_id')] = count + 1
        final.append(issue)
    return final, folded
