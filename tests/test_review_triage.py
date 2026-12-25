import unittest

from src.review_triage import triage_issues

SHADOW = [{'element_ids': ['a'], 'signals': ['유사도 낮음']},
          {'element_ids': ['b'], 'signals': []}]


def issue(eid, severity, kind, quote='q', reason=''):
    return {'element_id': eid, 'severity': severity, 'kind': kind,
            'source_quote': quote, 'reason': reason}


class ReviewTriageTests(unittest.TestCase):
    def test_uncertain_folds_without_overlap(self):
        kept, folded = triage_issues(
            [issue('b', 'uncertain', 'meaning'),
             issue('a', 'uncertain', 'meaning'),
             issue('b', 'uncertain', 'number')], SHADOW)
        self.assertEqual(len(kept), 2)
        self.assertEqual(len(folded), 1)
        self.assertEqual(kept[0]['triage_priority'], 'high')

    def test_same_meaning_error_folds(self):
        kept, folded = triage_issues(
            [issue('b', 'error', 'meaning', reason='의미는 같지만 표현 방식이 다릅니다'),
             issue('a', 'error', 'meaning', quote='r', reason='의미가 달라졌습니다')],
            SHADOW)
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(folded), 1)

    def test_duplicates_collapse(self):
        kept, folded = triage_issues(
            [issue('b', 'uncertain', 'number'), issue('b', 'error', 'number')], SHADOW)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['severity'], 'error')
        self.assertEqual(len(folded), 1)

    def test_per_element_cap_keeps_errors(self):
        issues = [issue('b', 'error', 'number', quote=str(i), reason='다름')
                  for i in range(3)]
        issues.append(issue('b', 'uncertain', 'number', quote='n'))
        kept, folded = triage_issues(issues, SHADOW)
        self.assertEqual(len(kept), 3)
        self.assertEqual(len(folded), 1)


if __name__ == '__main__':
    unittest.main()
