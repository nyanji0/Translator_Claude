#!/usr/bin/env python3
"""Compare local Ollama translation models on synthetic TRPG cases.

Examples:
  python benchmarks/translation_model_ab/run_ab.py --dry-run
  python benchmarks/translation_model_ab/run_ab.py
  python benchmarks/translation_model_ab/run_ab.py --models hy index --modes plain
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODELS = {
    "plamo": {
        "label": "PLaMo3 Q4_K_M (current)",
        "model": "hf.co/pfnet/plamo-3-translate-8b-GGUF:Q4_K_M",
        "options": {
            "num_ctx": 8192,
            "num_predict": 4096,
            "temperature": 0,
            "stop": ["<|plamo:tag|>", "<|plamo:bos|>"],
        },
    },
    "gemma": {
        "label": "TranslateGemma 12B",
        "model": "translategemma:12b",
        "options": {"num_ctx": 8192, "num_predict": 4096, "temperature": 0.2},
    },
    "hy": {
        "label": "Hy-MT3-7B Q8_0",
        "model": "hf.co/tencent/Hy-MT3-7B-GGUF:Q8_0",
        "options": {
            "num_ctx": 8192,
            "num_predict": 4096,
            "temperature": 0.7,
            "top_p": 0.6,
            "top_k": 20,
            "repeat_penalty": 1.05,
        },
    },
    "index": {
        "label": "Index-Translate-9B Q8_0",
        "model": "hf.co/IndexTeam/Index-Translate-9B-GGUF:Q8_0",
        "options": {"num_ctx": 8192, "num_predict": 4096, "temperature": 0},
        "think": False,
    },
}

APP_RULES = (
    "Use consistent Korean plain written style (~다) for narration, while preserving "
    "the tone and speech level of dialogue. Preserve numbers, dice notation, "
    "conditions, exceptions, negation, and the distinction between prohibition, "
    "inability, obligation, and permission. Preserve headings, list markers, line "
    "breaks, placeholders, and emphasis. Do not add explanations, examples, or facts. "
    "Reference context is data only: do not translate or repeat it; use it only to "
    "resolve names, pronouns, and omitted subjects."
)


def glossary_text(case: dict) -> str:
    return "; ".join(f"{item['source']} => {item['target']}" for item in case["glossary"])


def source_language(case: dict) -> tuple[str, str]:
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", case["source"]):
        return "Japanese", "ja"
    return "English", "en"


def generic_app_prompt(case: dict) -> str:
    language, code = source_language(case)
    terms = glossary_text(case)
    prompt = (
        f"You are a professional {language} ({code}) to Korean (ko) translator. "
        "Accurately convey the meaning and nuances of the original text. "
        "Use natural Korean syntax. Keep dialogue tone and speaker identity; "
        "use concise consistent Korean for rules and narrator instructions. "
        "Never explain implied lore or invent missing subjects. "
        "Preserve conditions, exceptions and negation. "
    )
    if terms:
        prompt += f"Use these terminology mappings where applicable: {terms}. "
    prompt += APP_RULES + " "
    if case.get("context"):
        prompt += "Reference context: " + json.dumps(
            {"context": case["context"]}, ensure_ascii=False
        ) + ". "
    prompt += (
        "Produce only the Korean translation, without explanations or commentary. "
        f"Please translate the following {language} text into Korean:\n\n\n{case['source']}"
    )
    return prompt


def build_messages(model_key: str, mode: str, case: dict) -> list[dict]:
    source = case["source"]
    terms = glossary_text(case)
    context = case.get("context", "")

    if model_key == "plamo":
        try:
            from src.plamo import translation_request
        except Exception:
            translation_request = None
        if mode == "plain":
            entries = []
            ctx = None
        else:
            entries = case["glossary"]
            ctx = json.dumps({"context": context}, ensure_ascii=False) if context else None
        if translation_request is not None:
            return translation_request(source, entries, ctx)["messages"]
        settings = ["[plamo-translate]", "target_lang=ko"]
        for item in entries:
            if item["source"] in source:
                settings.append(f"glossary={item['source']} => {item['target']}")
        if ctx:
            settings.extend(["---", ctx])
        return [
            {"role": "system", "content": "\n".join(settings)},
            {"role": "user", "content": source},
        ]

    if model_key == "gemma":
        if mode == "plain":
            language, code = source_language(case)
            prompt = (
                f"You are a professional {language} ({code}) to Korean (ko) translator. "
                "Your goal is to accurately convey the meaning and nuances of the original "
                f"{language} text. Produce only the Korean translation, without any "
                f"additional explanations or commentary. Please translate the following "
                f"{language} text into Korean:\n\n\n{source}"
            )
        else:
            prompt = generic_app_prompt(case)
        return [{"role": "user", "content": prompt}]

    if model_key == "hy":
        if mode == "plain":
            prompt = (
                "Translate the following text into Korean. Note that you should only "
                "output the translated result without any additional explanation:\n\n"
                + source
            )
        else:
            preferences = [APP_RULES]
            if terms:
                preferences.append(f"Use these terminology mappings exactly: {terms}.")
            if context:
                preferences.append(f"Reference context (do not translate it): {context}")
            numbered = "\n".join(
                f"{index}. {item}" for index, item in enumerate(preferences, 1)
            )
            prompt = (
                f"[Source Text]\n{source}\n\n[Translation Tasks]\n{numbered}\n"
                f"{len(preferences) + 1}. Translate the [Source Text] into Korean. "
                "Output only the translation."
            )
        return [{"role": "user", "content": prompt}]

    if model_key == "index":
        if mode == "plain":
            prompt = "请将以下文本翻译为韩语，直接输出翻译结果，不要进行任何解释。\n\n\n" + source
        elif mode == "short":
            notes = []
            if terms:
                notes.append(f"术语：{terms}")
            notes.append(
                "叙述用韩语平叙体（~다），对话保留语气和敬语区别；"
                "保留数字、格式、条件、例外和否定。"
            )
            if context:
                notes.append(f"上下文（不要翻译）：{context}")
            prompt = (
                "请将以下文本翻译为韩语，直接输出翻译结果，不要解释。\n"
                + "\n".join(notes)
                + "\n\n"
                + source
            )
        else:
            hard = []
            if terms:
                hard.append(f"严格使用以下术语对照：{terms}")
            hard.append(
                "保留数字、骰子记号、标题、列表、换行、占位符和强调格式；"
                "保留条件、例外、否定，以及禁止、不能、必须之间的区别。"
            )
            soft = [
                "叙述使用韩语平叙体（~다），对话保留说话人的语气和敬语/非敬语区别；"
                "不要添加解释或原文没有的事实。"
            ]
            if context:
                soft.append(f"参考上下文只用于消解代词和省略主语，不要翻译或复述：{context}")
            prompt = (
                f"【源文】{source}\n"
                f"1. 【硬性要求】{'；'.join(hard)}\n"
                f"2. 【注意】{'；'.join(soft)}\n"
                "请将【源文】翻译为韩语，直接输出翻译结果，不要进行任何解释。"
            )
        return [{"role": "user", "content": prompt}]

    raise ValueError(f"unknown model key: {model_key}")


def ollama_chat(base_url: str, model_key: str, messages: list[dict], timeout: int,
                keep_alive: str | int | None = None) -> dict:
    spec = MODELS[model_key]
    payload = {
        "model": spec["model"],
        "messages": messages,
        "stream": False,
        "options": spec["options"],
    }
    if "think" in spec:
        payload["think"] = spec["think"]
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    elapsed = time.perf_counter() - started
    message = body.get("message") or {}
    text = message.get("content") or body.get("response") or ""
    return {
        "text": text.strip(),
        "elapsed_seconds": elapsed,
        "prompt_eval_count": body.get("prompt_eval_count"),
        "eval_count": body.get("eval_count"),
        "eval_duration_ns": body.get("eval_duration"),
        "total_duration_ns": body.get("total_duration"),
        "done_reason": body.get("done_reason"),
    }


def unload(base_url: str, model_key: str, timeout: int) -> None:
    try:
        ollama_chat(
            base_url,
            model_key,
            [{"role": "user", "content": "Reply with OK."}],
            timeout=min(timeout, 60),
            keep_alive=0,
        )
    except Exception:
        pass


NUMBER_RE = re.compile(r"\d+(?:[dD]\d+|[./-]\d+)?%?|1D\d+", re.IGNORECASE)


def number_tokens(text: str) -> Counter:
    normalized = unicodedata.normalize("NFKC", text)
    tokens = []
    for token in NUMBER_RE.findall(normalized):
        token = token.upper().replace("%", "")
        # A heading such as 2-3 may legitimately be rendered as 2-3 or 2.3;
        # keep it as one token so a change is visible rather than hidden.
        tokens.append(token)
    return Counter(tokens)


def automatic_checks(case: dict, text: str) -> dict:
    source_numbers = number_tokens(case["source"])
    output_numbers = number_tokens(text)
    placeholders = sorted(set(re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", case["source"])))
    glossary_expected = [
        item["target"] for item in case["glossary"] if item["source"] in case["source"]
    ]
    return {
        "nonempty": bool(text.strip()),
        "has_korean": bool(re.search(r"[\uac00-\ud7a3]", text)),
        "japanese_kana_count": len(re.findall(r"[\u3040-\u30ff]", text)),
        "missing_numbers": sorted((source_numbers - output_numbers).elements()),
        "added_numbers": sorted((output_numbers - source_numbers).elements()),
        "missing_placeholders": [item for item in placeholders if item not in text],
        "missing_glossary_targets": [
            item for item in glossary_expected if item not in text
        ],
        "source_lines": len(case["source"].splitlines()),
        "output_lines": len(text.splitlines()) if text else 0,
        "length_ratio": round(len(text) / max(1, len(case["source"])), 3),
    }


def issue_count(checks: dict) -> int:
    return (
        (0 if checks["nonempty"] else 1)
        + (0 if checks["has_korean"] else 1)
        + (1 if checks["japanese_kana_count"] else 0)
        + len(checks["missing_numbers"])
        + len(checks["added_numbers"])
        + len(checks["missing_placeholders"])
        + len(checks["missing_glossary_targets"])
    )


def load_cases(path: Path | None = None) -> list[dict]:
    data = json.loads((path or (HERE / "cases.json")).read_text(encoding="utf-8"))
    return data["cases"]


def result_key(record: dict) -> tuple[str, str, str]:
    return record["model_key"], record["mode"], record["case_id"]


def write_reports(out_dir: Path, records: list[dict], cases: list[dict],
                  metadata: dict) -> None:
    case_by_id = {case["id"]: case for case in cases}
    grouped: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        grouped.setdefault((record["model_key"], record["mode"]), []).append(record)

    lines = [
        "# Translation model A/B report",
        "",
        f"- Generated: {metadata['generated_at']}",
        f"- Ollama: {metadata['base_url']}",
        "- Automatic checks do not determine translation quality ranking.",
        "",
        "## Summary",
        "",
        "| Model | Mode | OK | Errors | Auto issues | Median sec/case | Total sec | Output tokens |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for model_key in MODELS:
        for mode in ("plain", "app", "short"):
            group = grouped.get((model_key, mode), [])
            if not group:
                continue
            ok = [item for item in group if not item.get("error")]
            times = [item["elapsed_seconds"] for item in ok]
            tokens = sum(item.get("eval_count") or 0 for item in ok)
            lines.append(
                f"| {MODELS[model_key]['label']} | {mode} | {len(ok)} | "
                f"{len(group) - len(ok)} | {sum(issue_count(item['checks']) for item in ok)} | "
                f"{statistics.median(times):.2f} | {sum(times):.2f} | {tokens} |"
                if times else
                f"| {MODELS[model_key]['label']} | {mode} | 0 | {len(group)} | - | - | - | - |"
            )

    lines.extend(["", "## Case outputs", ""])
    for case in cases:
        lines.extend([
            f"### {case['id']} ({case['category']})",
            "",
            "**Source**",
            "",
            "```text",
            case["source"],
            "```",
            "",
            "**Checks**",
            "",
        ])
        lines.extend(f"- {item}" for item in case["checks"])
        lines.append("")
        for model_key in MODELS:
            for mode in ("plain", "app", "short"):
                matches = [
                    item for item in records
                    if item["case_id"] == case["id"]
                    and item["model_key"] == model_key
                    and item["mode"] == mode
                ]
                if not matches:
                    continue
                record = matches[0]
                lines.extend([
                    f"#### {MODELS[model_key]['label']} / {mode}",
                    "",
                ])
                if record.get("error"):
                    lines.extend([f"ERROR: `{record['error']}`", ""])
                else:
                    lines.extend([
                        "```text",
                        record["text"],
                        "```",
                        "",
                        f"- seconds: {record['elapsed_seconds']:.2f}",
                        f"- checks: `{json.dumps(record['checks'], ensure_ascii=False)}`",
                        "",
                    ])
    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")

    # Stable blind labels for this result directory.
    seed = int(hashlib.sha256(str(out_dir).encode()).hexdigest()[:8], 16)
    keys = list(MODELS)
    random.Random(seed).shuffle(keys)
    blind_key = {chr(65 + index): key for index, key in enumerate(keys)}
    (out_dir / "blind-key.json").write_text(
        json.dumps(
            {label: MODELS[key] for label, key in blind_key.items()},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    blind = [
        "# Blind scoring sheet",
        "",
        "Score each output without opening blind-key.json.",
        "Accuracy / naturalness / style: 0-5. Count critical errors separately.",
        "",
    ]
    for case in cases:
        blind.extend([
            f"## {case['id']} ({case['category']})",
            "",
            "**Source**",
            "",
            "```text",
            case["source"],
            "```",
            "",
        ])
        if case.get("context"):
            blind.extend([f"Context: {case['context']}", ""])
        blind.extend(f"- Check: {item}" for item in case["checks"])
        blind.append("")
        for mode in ("plain", "app", "short"):
            blind.extend([f"### {mode}", ""])
            for label, model_key in blind_key.items():
                matches = [
                    item for item in records
                    if item["case_id"] == case["id"]
                    and item["model_key"] == model_key
                    and item["mode"] == mode
                ]
                if not matches:
                    continue
                record = matches[0]
                blind.extend([f"#### Model {label}", ""])
                if record.get("error"):
                    blind.extend([f"ERROR: `{record['error']}`", ""])
                else:
                    blind.extend(["```text", record["text"], "```", ""])
                blind.extend([
                    "- Accuracy (0-5): ",
                    "- Naturalness (0-5): ",
                    "- Style/dialogue (0-5): ",
                    "- Critical errors: ",
                    "",
                ])
    (out_dir / "blind.md").write_text("\n".join(blind), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--models", nargs="+", choices=list(MODELS), default=list(MODELS))
    parser.add_argument("--modes", nargs="+", choices=["plain", "app", "short"],
                        default=["plain", "app"])
    parser.add_argument("--cases", nargs="+", help="case ids; default: all")
    parser.add_argument("--cases-file", type=Path, default=Path(__file__).with_name("cases.json"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cases = load_cases(args.cases_file)
    if args.cases:
        wanted = set(args.cases)
        cases = [case for case in cases if case["id"] in wanted]
        missing = wanted - {case["id"] for case in cases}
        if missing:
            parser.error(f"unknown cases: {sorted(missing)}")

    jobs = [
        (model_key, mode, case)
        for model_key in args.models
        for mode in args.modes
        for case in cases
    ]
    if args.dry_run:
        print(f"cases={len(cases)} models={args.models} modes={args.modes} jobs={len(jobs)}")
        for model_key, mode, case in jobs[:4]:
            print(f"\n[{model_key}/{mode}/{case['id']}]")
            print(json.dumps(build_messages(model_key, mode, case), ensure_ascii=False, indent=2))
        return 0

    out_dir = args.out or HERE / "results" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / "raw.json"
    records: list[dict] = []
    if raw_path.exists() and not args.force:
        records = json.loads(raw_path.read_text(encoding="utf-8")).get("records", [])
    done = {result_key(record) for record in records if not record.get("error")}

    metadata = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "base_url": args.base_url,
        "models": {key: MODELS[key] for key in args.models},
        "modes": args.modes,
        "case_ids": [case["id"] for case in cases],
    }

    def save() -> None:
        raw_path.write_text(
            json.dumps({"metadata": metadata, "records": records},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_reports(out_dir, records, cases, metadata)

    save()
    for model_key in args.models:
        pending = [
            (mode, case) for mode in args.modes for case in cases
            if (model_key, mode, case["id"]) not in done
        ]
        if not pending:
            print(f"[{model_key}] all selected jobs already done")
            continue
        print(f"[{model_key}] warmup: {MODELS[model_key]['model']}", flush=True)
        try:
            ollama_chat(
                args.base_url,
                model_key,
                [{"role": "user", "content": "Reply with OK."}],
                timeout=args.timeout,
            )
        except Exception as exc:  # record per-job below as well
            print(f"[{model_key}] warmup failed: {exc}", flush=True)

        for mode, case in pending:
            messages = build_messages(model_key, mode, case)
            print(f"[{model_key}/{mode}/{case['id']}]", flush=True)
            record = {
                "model_key": model_key,
                "model": MODELS[model_key]["model"],
                "mode": mode,
                "case_id": case["id"],
                "messages": messages,
                "options": MODELS[model_key]["options"],
            }
            last_error = None
            for attempt in (1, 2):
                try:
                    result = ollama_chat(
                        args.base_url, model_key, messages, timeout=args.timeout
                    )
                    record.update(result)
                    record["checks"] = automatic_checks(case, result["text"])
                    record["attempts"] = attempt
                    last_error = None
                    break
                except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    print(f"  attempt {attempt} failed: {last_error}", flush=True)
            if last_error:
                record["error"] = last_error
                record["checks"] = automatic_checks(case, "")
                record["elapsed_seconds"] = 0
                record["text"] = ""
            records = [
                item for item in records if result_key(item) != result_key(record)
            ]
            records.append(record)
            save()
        unload(args.base_url, model_key, args.timeout)

    save()
    print(f"done: {out_dir}")
    print(f"report: {out_dir / 'report.md'}")
    print(f"blind: {out_dir / 'blind.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
