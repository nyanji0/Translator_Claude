# Plan: UI/UX Improvement and Functionality Enhancement (mod_0911)

## Context
The current translation tool requires several UX and functional improvements to align with user expectations:
- The progress bar lacks proper visual feedback (color and smooth movement).
- The UI layout for chunk interaction is cluttered and non-standard.
- Chunk indexing in the GUI is inconsistent with the logs (mix of 0-based and 1-based).
- Exporting is limited to a single file, whereas the user needs both `.md` and `.txt`.
- Re-translating a specific chunk does not refresh the UI, requiring a manual or full restart.

## Implementation Strategy

### 1. Progress Bar Enhancement
- **File:** `src/gui.py`
- **Action:** 
    - Modify the `progress_bar` styling to use `yellow`.
    - Ensure the progress value passed from the engine (`index / total_chunks`) correctly drives the visual width. Since the engine reports at the start and end of each chunk, the bar will move in discrete steps. I will verify if any smoothing is needed, but primarily focus on the color and correct ratio.

### 2. UI Layout & Button Reorganization
- **File:** `src/gui.py`
- **Action:**
    - In `_setup_ui`, modify the `interaction_panel` grid configuration.
    - Place `chunk_combo`, `btn_retranslate`, and `btn_export` in `row=0` of the `interaction_panel`.
    - Adjust `columnspan` or `weight` to ensure they are well-aligned and occupy the row effectively.
    - Specifically: `chunk_combo` (col 0), `btn_retranslate` (col 1), `btn_export` (col 2).

### 3. Unified 1-based Indexing
- **Files:** `src/gui.py`
- **Action:**
    - **Verification:** Check `_update_chunk_selector`. It currently uses `f'Chunk {i}'`. Since `i` comes from `chunk_{i}.md` and the engine saves files as `chunk_{index + 1}.md`, this is already 1-based. I will ensure this remains robust.
    - **Verification:** Check `_add_integrity_error`. It uses `chunk_idx` from the log. The log says `chunk {index + 1}`. This is also 1-based.
    - **Adjustment:** Ensure `_start_retranslation` correctly parses the string `"Chunk X"` back to `X-1` to interact with the engine.
    - **Consistency:** Ensure all log messages related to chunk numbers (e.g., `Translating chunk X/Y`) are consistently 1-based.

### 4. Dual-Format Export
- **Files:** `src/gui.py`, `src/translator_engine.py`
- **Action:**
    - **`src/gui.py` (`_run_manual_export`):** 
        - After the user selects a path for the `.md` file, automatically derive the `.txt` filename.
        - Call the engine to perform both saves.
    - **`src/translator_engine.py` (`export_all_chunks`):** 
        - Modify this method to accept a list of extensions or handle multiple files.
        - Alternatively, the engine can provide a method to get the merged content, and the GUI can handle the two file writes. I will go with the latter for cleaner separation: `engine.get_merged_content(chunks_dir)` and let the GUI write the two files.

### 5. Re-translation UX Fix (Auto-Refresh)
- **Files:** `src/translator_engine.py`, `src/gui.py`
- **Action:**
    - **`src/translator_engine.py` (`translate_specific_chunk`):** 
        - Add `text_callback: Optional[Callable[[str], None]] = None` to the method signature.
        - After writing the `chunk_path`, if `text_callback` is provided, call it with the `translated_text`.
    - **`src/gui.py` (`_run_retranslation_wrapper`):**
        - Define a local `text_cb` that puts the text into `self.text_queue`.
        - Pass this `text_cb` to `engine.translate_specific_chunk`.

## Critical Files to Modify
- `src/gui.py`
- `src/translator_engine.py`

## Verification Plan
1. **Startup & Translation:** Run the app, select a file, and start translation.
    - Verify the progress bar is yellow and moves correctly.
    - Verify logs show `Translating chunk 1/N`, `2/N`, etc.
2. **Integrity Check:** Force/simulate an integrity error.
    - Verify a button appears in the list labeled `Chunk X Error` (where X is 1-based).
3. **Re-translation:** Select a chunk from the combo box or integrity list and click `re-translate chunk`.
    - Verify the engine re-translates that specific chunk.
    - **Crucial:** Verify the '번역본' (Translation) textbox updates immediately without a full restart.
4. **Export:** Click the `Export` button.
    - Select a save path (e.g., `test.md`).
    - Verify that both `test.md` and `test.txt` are created in the target directory.
5. **Indexing Check:** Ensure selecting `Chunk 1` in the UI correctly triggers re-translation for index `0` in the engine.
