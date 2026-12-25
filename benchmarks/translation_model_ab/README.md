# Translation model A/B

Local Ollama comparison for Translator_Claude's body translation model.
It does not change the app's default model.

## Models

```powershell
ollama pull hf.co/tencent/Hy-MT3-7B-GGUF:Q8_0
ollama pull hf.co/IndexTeam/Index-Translate-9B-GGUF:Q8_0
ollama list
```

The benchmark also uses the already installed PLaMo3 Q4_K_M and
TranslateGemma 12B models.

## Run

From the repository root:

```powershell
python benchmarks\translation_model_ab\run_ab.py --dry-run
python benchmarks\translation_model_ab\run_ab.py
```

The full run is 4 models x 12 cases x 2 modes (`plain`, `app`) = 96 calls.
Results are written to `benchmarks/translation_model_ab/results/<timestamp>/`:

- `raw.json`: prompts, responses, timing, token counts, errors, automatic checks
- `report.md`: named comparison and case outputs
- `blind.md`: scoring sheet with model names hidden
- `blind-key.json`: blind label mapping; open only after scoring

Useful partial runs:

```powershell
python benchmarks\translation_model_ab\run_ab.py --models hy index
python benchmarks\translation_model_ab\run_ab.py --modes plain
python benchmarks\translation_model_ab\run_ab.py --cases case-01 case-03
```

Re-running with the same `--out` directory skips successful jobs unless
`--force` is given.
