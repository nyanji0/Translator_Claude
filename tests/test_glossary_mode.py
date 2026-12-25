import unittest

from src.glossary.loader import normalize_glossary


def modes(entries):
    data = normalize_glossary({'glossary': entries})
    return {e['source']: e['application_mode'] for e in data['glossary']}


class GlossaryModeTests(unittest.TestCase):
    def test_proposed_names_stay_required_others_reference(self):
        result = modes([
            {'source': '田中', 'target': '다나카', 'status': 'proposed',
             'category': 'person', 'application_mode': 'required'},
            {'source': 'ヒノキの湯', 'target': '히노키탕', 'status': 'proposed',
             'category': 'place', 'application_mode': 'required'},
            {'source': 'むらしんぶん', 'target': '마을신문', 'status': 'proposed',
             'category': 'item', 'application_mode': 'required'},
            {'source': '技能', 'target': '기능', 'status': 'proposed',
             'category': 'skill', 'application_mode': 'required'},
        ])
        self.assertEqual(result['田中'], 'required')
        self.assertEqual(result['ヒノキの湯'], 'required')
        self.assertEqual(result['むらしんぶん'], 'reference')
        self.assertEqual(result['技能'], 'reference')

    def test_approved_entries_keep_required(self):
        result = modes([
            {'source': 'むらしんぶん', 'target': '마을신문', 'status': 'approved',
             'category': 'item', 'application_mode': 'required'},
        ])
        self.assertEqual(result['むらしんぶん'], 'required')


if __name__ == '__main__':
    unittest.main()
