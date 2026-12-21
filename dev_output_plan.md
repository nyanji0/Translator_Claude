# 🚀 Implementation Plan: Localize Output Directory to Source File Location

## 🎯 Goal
Modify the translation output logic so that all intermediate and final translation files (`chunks`, `images`, `progress.json`, etc.) are stored in an `outputs` folder located in the same directory as the original input file, instead of being forced into the project's root `outputs/translated/` directory.

**Example:**
- **Input:** `C:\Example\examp\document.pdf`
- **Current Output:** `C:\projekt\Translator_Claude\outputs\translated\document\...`
- **New Output:** `C:\Example\examp\outputs\...`

---

## 🛠️ Implementation Steps

### Phase 1: Engine Logic Update (`src/translator_engine.py`)
The engine needs to support a "flat" output mode where it doesn't automatically add the `translated/<base_name>` subdirectories.

1.  **Modify `translate_document` signature:**
    - Add a new parameter `use_local_output: bool = False`.
2.  **Update directory construction logic:**
    - If `use_local_output` is `True`:
        - `target_output_dir` should be set directly to the provided `output_dir`.
        - Skip the `os.path.join(output_dir, "translated", base_name)` step.
    - If `False` (default/legacy):
        - Keep existing behavior: `os.path.join(output_dir, "translated", base_name)`.
3.  **Ensure `chunks_dir` and `target_image_dir` follow the new `target_output_dir`.**
4.  **Verify `ProgressManager` initialization:**
    - Ensure it receives the correct `target_output_dir`.

### Phase 2: GUI Logic Update (`src/gui.py`)
The GUI needs to calculate the correct local path and pass the new flag to the engine.

1.  **Update `_start_translation` logic:**
    - Calculate `local_output_dir`: `os.path.join(os.path.dirname(os.path.abspath(self.input_path)), "outputs")`.
    - Pass `output_dir=local_output_dir` and `use_local_output=True` to the engine.
2.  **Update `_run_engine_wrapper`:**
    - Ensure the wrapper passes these arguments correctly to `self.engine.translate_document`.
3.  **Update `_update_chunk_selector` (Re-translation support):**
    - Currently, it hardcodes `os.path.join(OUTPUT_BASE, 'translated', self.current_base_name, 'chunks')`.
    - This must be updated to find the chunks based on the actual input file's location to support the new mode.
4.  **Update `_run_retranslation_wrapper`:**
    - Adjust how `target_output_dir` is derived so it points to the local `outputs` folder instead of the project's root.

### Phase 3: Verification & Testing
1.  **Manual Test (GUI):**
    - Select a file from a non-project directory (e.g., `C:\Test\file.docx`).
    - Run translation.
    - Verify `C:\Test\outputs\` is created and contains `chunks/`, `images/`, `progress.json`, and the `_translated.md` file.
2.  **Regression Test:**
    - Ensure the engine still works correctly if called without the new flag (for any potential internal scripts).
3.  **Cleanup Check:**
    - Verify that the old `outputs/translated/` structure isn't being cluttered with empty/partial files if the process is interrupted.

---

## ⚠️ Potential Risks & Mitigations
- **Risk:** Broken relative paths for images.
    - **Mitigation:** Ensure `base_dir` passed to exporters (`PdfExporter`, `DocxExporter`) is correctly set to the new `target_output_dir`.
- **Risk:** Re-translation (Chunk selection) fails because it looks in the wrong place.
    - **Mitigation:** Update the logic to derive the output path from the input file path rather than a global constant.
