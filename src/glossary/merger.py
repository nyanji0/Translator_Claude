import copy
from src.glossary.loader import CONFIDENCE, normalize_glossary


class GlossaryMerger:
    """Retain established translations; surface conflicts rather than overwriting them."""
    def __init__(self, existing):
        self.existing = normalize_glossary(existing or {})

    def merge(self, new_data):
        incoming = normalize_glossary(new_data)
        result = copy.deepcopy(self.existing)
        by_source = {item["source"]: item for item in result["glossary"]}
        for item in incoming["glossary"]:
            old = by_source.get(item["source"])
            if old is None:
                by_source[item["source"]] = copy.deepcopy(item)
                continue
            if item["target"] != old["target"]:
                conflict = {"source": item["source"], "target": old["target"],
                            "candidate": item["target"], "reason": "번역 후보 충돌: 기존 번역어 유지"}
                if conflict not in result["needs_review"]:
                    result["needs_review"].append(conflict)
            else:
                old["confidence"] = max((old["confidence"], item["confidence"]), key=CONFIDENCE.get)
            old["aliases"] = list(dict.fromkeys(old["aliases"] + item["aliases"]))
            if not old["context"]:
                old["context"] = item["context"]
        result["glossary"] = list(by_source.values())
        for item in incoming["needs_review"]:
            if item not in result["needs_review"]:
                result["needs_review"].append(copy.deepcopy(item))
        self.existing = normalize_glossary(result)
        return self.existing
