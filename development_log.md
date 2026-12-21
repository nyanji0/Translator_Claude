
# File: Processed_Glossary.md

# 🛠️ Glossary Extractor Progress

## ✅ Completed Tasks
### [1.1] Term Pattern Definition and Regex Design
- [x] Created `src/glossary_extractor.py`.
- [x] Implemented pattern extraction logic for `Term: Definition` and `Term - Definition`.
- [x] Implemented text preprocessing logic.
- [x] Completed basic unit tests.

### [1.2] LLM Prompt Engineering
- [x] Designed prompt templates for Ollama (LLM).
- [x] Implemented LLM response parsing logic (`_parse_formatted_output`).
- [x] Completed unit tests using Mock LLM.

### [1.3] Chunk-based Extraction Loop Implementation (using Generator)
- [x] Integrated text splitting logic using `MarkdownChunker`.
- [x] Completed pipeline implementation that calls LLM for each chunk and integrates results into a single Dictionary.

### [1.4] Glossary Manager Development (File Storage/Management)
- [x] Implemented automatic creation and management logic for the `glossary/` folder.
- [x] Implemented `{scenario_name}-glossary.json` naming convention and storage logic.
- [x] Implemented existing glossary loading and merging functionality.

### [1.5] Unit Testing
- [x] Created and verified `tests/test_glossary_manager.py`.

### [2.1] UI Structure Construction (CTkTabview)
- [x] Implemented separate "Translation" and "Glossary Extractor" tabs in `src/gui.py`.
- [x] Refactored layout to make panels dependent on the tab parent.

## 🚧 In Progress
### [2.2] Actual Ollama Integration and Extraction Logic Replacement
- [ ] Replace DummyLLM in `_run_glossary_extraction` with actual Ollama API calls.
- [ ] Integrate extraction process logs for real-time output in the GUI `logs_textbox`.

### [2.3] Data Visualization and Management UI Completion
- [ ] Refine logic to display extracted results in a `Treeview`.
- [ ] Complete functionality for reviewing and saving extracted data.

## 📅 Upcoming Plan
- [ ] Phase 3: Project Integration and Automation (Automatically apply glossary to the Translation Engine)


## format (⚠️ 철회 - 아이디어 단계)

### [철회] 프로젝트 기능 구현 계획 (Project Implementation Plan for Layout-Preserving Translation)

**목표:** 프로젝트의 번역 엔진이 원본 파일의 레이아웃 및 데이터 구조(특히 2단/2단락 구성)를 자동으로 인식하고 보존하도록 기능을 확장함.

**구현 단계:**

1. **파일 타입별 분석 엔진(Parser) 강화:**
   - **Delimiter-based Parser:** TSV, CSV 등에서 구분자를 인식하여 `[원문] [구분자] [번역문]` 형태의 데이터 쌍을 생성하는 로직 구현.
   - **Structural Markdown Parser:** Markdown의 구조(헤더, 리스트, 코드 블록 등)를 유지하며 텍스트만 추출/번역하는 기능.
   - **Data-format Parser (JSON/XML):** 특정 노드의 Value만 골라 번역하도록 정규식 또는 AST(Abstract Syntax Tree) 기반 파싱 기능 구현.
   - **Visual Layout Parser (OCR/PDF):** 2단 구성을 인지하여 단(Column) 순서대로 텍스트를 정렬하는 추출 로직 통합.

2. **번역 엔진(Translation Engine) 업데이트:**
   - 추출된 구조적 데이터(Structure-aware data)를 입력으로 받아, 번역 후에도 동일한 구조를 반환하는 프로세스 구축.
   - 번역 시 문맥(Context) 유지를 위해 원문의 구조 정보(예: 단락 위치, 태그 등)를 프롬프트에 포함.

3. **결과물 생성기(Generator) 구현:**
   - 번역된 텍스트를 원본의 포맷(JSON, Markdown, etc.)으로 다시 직렬화(Serialization)하는 모듈 개발.
   - 원본 파일의 인코딩 및 줄 바꿈 형식을 유지.

**검증 단계:**
- **구조 무결성 테스트:** 번역 전/후 파일의 구조(Schema/Format) 비교 검증.
- **데이터 대응 테스트:** 원본과 번역문의 요소 개수 및 매핑 정확도 확인.
- **회귀 테스트:** 기존 단순 텍스트 번역 기능에 영향이 없는지 확인.

## Glossary

- 항목1: 정의1
- 항목2: 정의2

작업 완료


