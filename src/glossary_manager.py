import re
from pathlib import Path
from src.glossary.loader import GlossaryLoader, normalize_glossary, save_document

DEFAULT_GLOSSARY_DIR = Path(__file__).resolve().parent.parent / "glossary"


class GlossaryManager:
    """Series glossary catalog. No selection means empty, never combine other series."""
    def __init__(self, base_dir=None, scenario_name=None):
        self.base_dir = Path(base_dir) if base_dir is not None else DEFAULT_GLOSSARY_DIR
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.document = normalize_glossary({})
        if scenario_name:
            self.document = self.load_document(scenario_name)

    @property
    def glossary(self):
        return {e["source"]: e["target"] for e in self.document["glossary"]}

    @glossary.setter
    def glossary(self, value):
        self.document = normalize_glossary(value)

    def list_glossaries(self):
        return sorted(self._catalog(), key=str.casefold)

    def _catalog(self):
        files = sorted(self.base_dir.glob('*.json'))
        counts = {}
        for path in files:
            key = path.stem.removesuffix('-glossary').casefold()
            counts[key] = counts.get(key, 0) + 1
        result = {}
        use_filenames = any(count > 1 for count in counts.values())
        for path in files:
            name = path.stem.removesuffix('-glossary')
            label = path.name if use_filenames else name
            # Use filenames consistently to avoid collisions with other short labels.
            result[label] = path.resolve()
        return result

    def label_for(self, path):
        resolved = Path(path).resolve()
        return next(label for label, candidate in self._catalog().items() if candidate == resolved)

    @staticmethod
    def _safe_name(name):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("용어집 이름을 입력해 주세요.")
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name.strip()).replace(' ', '_').strip('. ')
        if not name or name in ('.', '..'):
            raise ValueError("유효한 용어집 이름을 입력해 주세요.")
        if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name, re.I):
            name = 'series_' + name
        return name[:100].lower()

    def resolve_path(self, name):
        wanted = name.casefold()
        for label, path in self._catalog().items():
            if label.casefold() == wanted or label.casefold() == self._safe_name(name).casefold():
                return path
        return (self.base_dir / f'{self._safe_name(name)}-glossary.json').resolve()

    def _get_file_path(self, scenario_name):
        return str(self.resolve_path(scenario_name))

    def load_document(self, name):
        return GlossaryLoader().load(self.resolve_path(name))

    def load_glossary(self, scenario_name):
        # Compatibility helper for the older flat-dictionary API.
        path = self.resolve_path(scenario_name)
        if not path.exists():
            return {}
        return {e['source']: e['target'] for e in GlossaryLoader().load(path)['glossary']}

    def save_glossary(self, scenario_name, glossary_data):
        return save_document(self.resolve_path(scenario_name), normalize_glossary(glossary_data, scenario_name))

    def save_new(self, series_name, data):
        """Create a distinct series even when a similarly named file already exists."""
        stem = self._safe_name(series_name)
        index = 1
        while True:
            name = stem if index == 1 else f'{stem}-{index}'
            path = self.base_dir / f'{name}-glossary.json'
            if (self.base_dir / f'{name}.json').exists():
                index += 1
                continue
            try:
                return save_document(path, normalize_glossary(data, series_name), exclusive=True)
            except FileExistsError:
                index += 1

    def clear_glossary(self):
        self.document = normalize_glossary({})

    def update_glossary(self, extracted_items):
        from src.glossary.merger import GlossaryMerger
        self.document = GlossaryMerger(self.document).merge(extracted_items)

    def save_to_file(self, file_path):
        return save_document(file_path, self.document)

    def remove_term(self, term):
        self.document['glossary'] = [e for e in self.document['glossary'] if e['source'] != term]

    def update_term(self, term, definition):
        if not isinstance(definition, str) or not definition.strip():
            raise ValueError('번역어는 비워 둘 수 없습니다.')
        for entry in self.document['glossary']:
            if entry['source'] == term:
                entry.update(target=definition.strip(), status='approved')

    def load_from_file(self, file_path):
        self.document = GlossaryLoader().load(file_path)
