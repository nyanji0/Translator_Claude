"""Canonical, backwards-compatible glossary validation and persistence."""
import copy
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

SCHEMA_VERSION = 1
CONFIDENCE = {"low": 0, "medium": 1, "high": 2}


def normalize_glossary(data, series_name=""):
    if isinstance(data, list):
        data = {"glossary": data}
    if not isinstance(data, dict):
        raise ValueError("용어집은 JSON 객체여야 합니다.")
    if "glossary" not in data:
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in data.items()):
            raise ValueError("기존 용어집은 원어: 번역어 문자열 쌍이어야 합니다.")
        data = {"glossary": [{"source": k, "target": v, "confidence": "high", "status": "approved"}
                              for k, v in data.items()]}
    if not isinstance(data["glossary"], list):
        raise ValueError("glossary 필드는 배열이어야 합니다.")
    if data.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError("지원하지 않는 용어집 버전입니다.")
    entries, seen = [], set()
    for raw in data["glossary"]:
        if not isinstance(raw, dict):
            raise ValueError("용어 항목은 객체여야 합니다.")
        source, target = raw.get("source"), raw.get("target")
        if not isinstance(source, str) or not source.strip() or not isinstance(target, str) or not target.strip():
            raise ValueError("모든 용어에는 비어 있지 않은 source(원어)와 target(한국어 번역어)이 필요합니다.")
        source = unicodedata.normalize("NFC", source.strip())
        if source in seen:
            raise ValueError(f"중복 원어가 있습니다: {source}")
        seen.add(source)
        aliases = raw.get("aliases", [])
        if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
            raise ValueError(f"{source}: aliases는 문자열 배열이어야 합니다.")
        confidence = raw.get("confidence", "medium")
        if confidence not in CONFIDENCE:
            raise ValueError(f"{source}: confidence는 high/medium/low 중 하나여야 합니다.")
        status = raw.get("status", "proposed")
        if status not in ("proposed", "approved"):
            raise ValueError(f"{source}: status는 proposed/approved 중 하나여야 합니다.")
        entry = {"source": source, "target": unicodedata.normalize("NFC", target.strip()),
                 "aliases": list(dict.fromkeys(unicodedata.normalize("NFC", a.strip())
                     for a in aliases if a.strip() and unicodedata.normalize("NFC", a.strip()) != source)),
                 "confidence": confidence, "status": status}
        for key, default in (("category", "other"), ("context", ""), ("translation_note", "")):
            value = raw.get(key, default)
            if not isinstance(value, str):
                raise ValueError(f"{source}: {key}는 문자열이어야 합니다.")
            entry[key] = value.strip()
        mode = raw.get('application_mode', 'required')
        if mode not in ('required', 'reference'):
            raise ValueError('application_mode는 required 또는 reference여야 합니다.')
        # Auto-extracted proposals must not carry the same force as terms the
        # user designated. Names/places stay required so their reading/meaning
        # based spelling is fixed even when review is skimmed; other proposed
        # entries are reference-only until approved in the review window.
        if status == 'proposed' and entry['category'] not in (
                'person', 'place', 'organization', 'name'):
            mode = 'reference'
        entry['application_mode'] = mode
        for key in ('scope_include', 'scope_exclude'):
            value = raw.get(key, '')
            if not isinstance(value, str):
                raise ValueError(f'{source}: {key}는 쉼표로 구분한 문자열이어야 합니다.')
            if value.strip():
                entry[key] = value.strip()
        override = raw.get('override_rulebook', False)
        if not isinstance(override, bool):
            raise ValueError(f'{source}: override_rulebook은 참/거짓이어야 합니다.')
        if override:
            entry['override_rulebook'] = True
        if not isinstance(raw.get('allow_original', False), bool):
            raise ValueError(f'{source}: allow_original은 참/거짓이어야 합니다.')
        if raw.get('allow_original'):
            entry['allow_original'] = True
        entries.append(entry)
    review = data.get("needs_review", [])
    if not isinstance(review, list) or any(not isinstance(item, dict) for item in review):
        raise ValueError("needs_review는 객체 배열이어야 합니다.")
    name = series_name or data.get("series_name", "")
    if not isinstance(name, str):
        raise ValueError("series_name은 문자열이어야 합니다.")
    metadata = data.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("metadata는 객체여야 합니다.")
    metadata = copy.deepcopy(metadata)
    adjustments = metadata.setdefault('automatic_adjustments', [])
    if not isinstance(adjustments, list):
        adjustments = metadata['automatic_adjustments'] = []
    key = lambda value: unicodedata.normalize('NFKC', value).casefold()
    canonical = {key(e['source']) for e in entries}
    for entry in entries:
        for alias in list(entry['aliases']):
            if key(alias) in canonical:
                record = {'kind': 'canonical_over_alias', 'source': entry['source'],
                          'alias': alias, 'target': entry['target']}
                if record not in adjustments:
                    adjustments.append(record)
                entry['aliases'].remove(alias)
    return {"schema_version": SCHEMA_VERSION, "series_name": name,
            "glossary": entries, "needs_review": copy.deepcopy(review), "metadata": copy.deepcopy(metadata)}


def save_document(path, data, *, exclusive=False):
    """Publish a complete JSON file; exclusive publication never overwrites a series."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = normalize_glossary(data)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temp, path)
        else:
            os.replace(temp, path)
        return str(path.resolve())
    finally:
        if os.path.exists(temp):
            os.remove(temp)


class GlossaryLoader:
    def load(self, path):
        return normalize_glossary(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def combine_glossaries(rulebook, series):
    """Resolve source/alias collisions without modifying either input."""
    common, local = normalize_glossary(rulebook), normalize_glossary(series)
    entries = copy.deepcopy(common['glossary'])
    conflicts = []
    def keys(entry):
        return {unicodedata.normalize('NFC', value).casefold() for value in [entry['source'], *entry['aliases']]}
    for entry in local['glossary']:
        overlaps = [e for e in entries if keys(e) & keys(entry)]
        if not overlaps:
            entries.append(copy.deepcopy(entry))
            continue
        override = entry.get('override_rulebook', False) and entry['status'] == 'approved'
        for existing in overlaps:
            if existing['target'] != entry['target']:
                conflicts.append({'source': entry['source'], 'rulebook_target': existing['target'],
                    'series_target': entry['target'], 'applied_target': entry['target'] if override else existing['target'],
                    'resolution': 'series_exception' if override else 'rulebook'})
        if override:
            entries = [e for e in entries if e not in overlaps]
            winner = copy.deepcopy(entry)
            for e in overlaps:
                winner['aliases'].extend([e['source'], *e['aliases']])
            entries.append(winner)
        else:
            # Preserve non-conflicting aliases of the series spelling too.
            winner = overlaps[0]
            other_keys = set().union(*(keys(e) for e in entries if e is not winner))
            winner['aliases'].extend(v for v in [entry['source'], *entry['aliases']] if v.casefold() not in other_keys)
    return normalize_glossary({'glossary': entries, 'needs_review': local['needs_review'] + common['needs_review']}), conflicts
