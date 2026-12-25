if __name__ == '__main__':
    from src.work_isolation import install
    install()

import os
import sys
from pathlib import Path
from src.runtime_logs import setup_runtime_logs, record_event

if __name__ == '__main__':
    setup_runtime_logs(capture_console=True)

# Some portable Python installations keep Tcl assets inside the environment.
for variable, folder in (("TCL_LIBRARY", "tcl8.6"), ("TK_LIBRARY", "tk8.6")):
    library = Path(sys.prefix) / "tcl" / folder
    if library.is_dir():
        os.environ.setdefault(variable, str(library))

import customtkinter as ctk
import re
import shutil
import threading
import queue
import json
import subprocess
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from src.error_dialog import show_error
from src.app_settings import ModelCombo, SettingsWindow, load as load_app_settings
from src.translator_engine import TranslationEngine, TranslationCancelled
from src.xlsx_links import XlsxLinkReviewRequired
from src.parser import DocParser
from src.models import ElementType
from src.exporter import DocxExporter, MarkdownMerger, PdfExporter, LayoutReviewRequired
from src.glossary.loader import GlossaryLoader
from src.glossary_manager import DEFAULT_GLOSSARY_DIR
from src.exporter import write_json_atomic
from src.glossary_editor import GlossaryEditor
from src.file_dialogs import ask_open_file

# --- Constants ---
TEMP_DIR = "temp_uploads"
OUTPUT_BASE = "outputs"
UI_SETTINGS_PATH = Path(__file__).resolve().parent.parent / "ui_settings.json"
RULEBOOK_DIR = Path(__file__).resolve().parent.parent / 'glossary'
NO_RULEBOOK = '공통 용어집: 선택 안 함'
AUTO_GLOSSARY = "선택 안 함 — 자동 추출"

# --- Helper Functions ---
_last_ollama_models = []

def get_ollama_models():
    """Use the server API; a slow CLI must not discard the last good list."""
    global _last_ollama_models
    import requests
    try:
        response = requests.get('http://localhost:11434/api/tags', timeout=(2, 3))
        response.raise_for_status()
        payload = response.json()
        rows = payload.get('models') if isinstance(payload, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get('name'), str) for row in rows):
            raise ValueError('Ollama 모델 목록 형식 오류')
        _last_ollama_models = list(dict.fromkeys(row['name'] for row in rows if row['name']))
    except (requests.RequestException, ValueError) as exc:
        record_event(f'[WARN] 모델 목록 조회 실패 · 마지막 정상 목록 유지: {type(exc).__name__}: {exc}', 'models')
    return list(_last_ollama_models)


def run_engine_task(engine, input_path, output_dir, log_queue, progress_queue, text_queue, result_queue):
    """Target function for the background thread."""
    try:
        def engine_log_callback(msg: str, progress: float = None):
            log_queue.put(msg)
            if progress is not None:
                progress_queue.put(progress)

        def engine_text_callback(text_data: tuple[str, bool]):
            text_queue.put(text_data)

        result_path = engine.translate_document(
            input_file_path=input_path,
            output_dir=output_dir,
            log_callback=engine_log_callback,
            text_callback=engine_text_callback
        )
        log_queue.put(f"[SUCCESS] Translation complete: {result_path}")
        result_queue.put({'type': 'success', 'path': result_path})
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        log_queue.put(f"[ERROR] {str(e)}\n{error_details}")
        result_queue.put({'type': 'error', 'message': f"{str(e)}\n{error_details}"})
    finally:
        log_queue.put("TASK_FINISHED")

# --- Main App ---
class TRPGTransApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        from src.app_settings import install_ui_font
        try:install_ui_font(self,load_app_settings().get('ui_font_family',''))
        except (OSError,ValueError):pass  # Existing settings error dialog below handles this.

        self.title("TRPG-Trans-Local")
        self.geometry("1200x850")

        # --- State Variables ---
        self.is_running = False
        self.engine = None
        self.input_path = ""
        self.current_base_name = ""
        self.intermediate_md_path = ""
        self.result_path = None
        self.source_text = ""
        self.translated_text = ""
        self.completed_chunks = []
        self.progress_completed_chunks = set()
        self.chunk_status_label = None
        self.current_activity = None
        self.current_start_progress = 0.0
        self.current_end_progress = 1.0
        self.total_chunks = 0
        self.completed_chunks_count = 0
        self.input_dir = ""
        self.target_output_dir = ""
        self.use_local_mode = False
        self.rulebook_path = None
        self.external_glossary_path = None

        # Queues
        self.log_queue = queue.Queue()
        self.progress_queue = queue.Queue()
        self.text_queue = queue.Queue()
        self.result_queue = queue.Queue()

        # Widgets (Initialized as None)
        self.file_entry = None
        self.model_combo = None
        self.btn_start = None
        self.btn_stop = None
        self.btn_download = None
        self.btn_export = None
        self.progress_bar = None
        self.text_source = None
        self.text_trans = None
        self.log_display = None

        # Ensure directories exist
        os.makedirs(TEMP_DIR, exist_ok=True)
        os.makedirs(OUTPUT_BASE, exist_ok=True)

        self._setup_ui()
        try:self._apply_app_settings(load_app_settings())
        except (OSError, ValueError) as exc:show_error("설정 읽기 실패", str(exc), parent=self)
        self._setup_drop_targets()
        self._setup_polling()

    def _apply_app_settings(self, settings, models=None):
        self.auto_model_roles=settings.get('auto_model_roles',True)
        for role,combo in [('translation',self.model_combo),('glossary',self.glossary_model_combo),('review',self.review_model_combo)]:
            if models is not None:combo.real_models=list(models)
            combo.apply_settings(settings,settings.get('default_models',{}).get(role,combo.get()))
        path=settings.get('default_rulebook')
        if path and Path(path).is_file():self._apply_rulebook_file(path)
        elif 'default_rulebook' in settings:self._clear_rulebook()
        self.label_glossary_model.configure(text='용어집 추출 모델 · 자동 배정' if self.auto_model_roles else '용어집 추출 모델')
        if self.auto_model_roles:
            self.glossary_model_combo.configure(state='disabled')
            self.review_model_combo.configure(state='disabled')

    @staticmethod
    def _language_code(label):
        from src.language_policy import LANGUAGES
        return next(code for code,name in LANGUAGES.items() if name==label)

    def _save_language_settings(self,*_):
        settings=load_app_settings()
        settings.update(source_language=self._language_code(self.source_language_combo.get()),
            target_language=self._language_code(self.target_language_combo.get()))
        write_json_atomic(UI_SETTINGS_PATH,settings)

    def _open_settings(self):
        try:
            if getattr(self,'settings_window',None) is not None and self.settings_window.winfo_exists():
                self.settings_window.lift();return
            self.settings_window=SettingsWindow(self,get_ollama_models)
        except Exception as exc:show_error('설정 오류',str(exc),parent=self)

    def _setup_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0) # Control Panel
        self.grid_rowconfigure(1, weight=0) # Status Panel
        self.grid_rowconfigure(2, weight=1) # Content Panel (Middle)
        self.grid_rowconfigure(3, weight=0) # Interaction Panel

        # --- [Area 0] Control Panel (Settings & Main Actions) ---
        self.control_panel = ctk.CTkFrame(self)
        self.control_panel.grid(row=0, column=0, padx=20, pady=10, sticky='ew')
        self.control_panel.grid_columnconfigure(0, weight=3)
        self.control_panel.grid_columnconfigure(1, weight=1)
        self.control_panel.grid_columnconfigure(2, weight=1)
        self.control_panel.grid_columnconfigure(3, weight=1)

        # File Selection
        self.file_label = ctk.CTkLabel(self.control_panel, text='파일을 선택하세요', text_color='gray')
        self.file_label.grid(row=0, column=0, padx=10, pady=(10, 0), sticky='w')
        self.file_entry = ctk.CTkEntry(self.control_panel, placeholder_text='선택된 파일 경로...')
        self.file_entry.grid(row=1, column=0, padx=10, pady=(0, 10), sticky='ew')
        self.btn_browse = ctk.CTkButton(self.control_panel, text='찾아보기', command=self._browse_file, width=100)
        self.btn_browse.grid(row=1, column=1, padx=(0, 10), pady=(0, 10), sticky='e')

        # Model Selector
        self.label_model = ctk.CTkLabel(self.control_panel, text='본문 번역 모델')
        self.label_model.grid(row=0, column=2, padx=10, pady=(10, 0), sticky='w')
        models = list(_last_ollama_models) or list(dict.fromkeys(load_app_settings().get("default_models", {}).values()))
        self.model_combo = ModelCombo(self.control_panel, values=models, state="readonly")
        self.model_combo.grid(row=1, column=2, padx=10, pady=(0, 10), sticky='ew')
        if models: self.model_combo.set(models[0])
        self.label_glossary_model = ctk.CTkLabel(self.control_panel, text='용어집 추출 모델')
        self.label_glossary_model.grid(row=1, column=3, padx=10, pady=(10, 0), sticky='w')
        self.glossary_model_combo = ModelCombo(self.control_panel, values=models, state="readonly")
        self.glossary_model_combo.grid(row=2, column=3, padx=10, pady=(0, 10), sticky='ew')
        if models: self.glossary_model_combo.set(models[0])
        self.review_model_combo = ModelCombo(self.control_panel, values=models, state='readonly')
        if models:
            self.review_model_combo.set(next((m for m in models if m.startswith('qwen3:')), models[0]))
        ctk.CTkLabel(self.control_panel, text='검수·자동 수정 모델').grid(row=6, column=3, padx=10, sticky='w')
        self.review_model_combo.grid(row=7, column=3, padx=10, sticky='ew')

        # Startup discovery runs off the Tk thread. All widget updates stay on Tk.
        model_results = queue.Queue()
        def discover_models():
            found = []
            for attempt in range(3):
                found = get_ollama_models()
                if found:break
                if attempt < 2:time.sleep(1)
            model_results.put(found)
        def apply_discovered_models():
            try:found = model_results.get_nowait()
            except queue.Empty:
                self.after(100, apply_discovered_models)
                return
            if found:
                for combo in (self.model_combo,self.glossary_model_combo,self.review_model_combo):
                    selected = combo.get()
                    combo.real_models=list(found)
                    combo.apply_settings(load_app_settings(),selected)
        threading.Thread(target=discover_models,daemon=True).start()
        self.after(100,apply_discovered_models)

        # Glossary Selector
        self.label_glossary = ctk.CTkLabel(self.control_panel, text='용어집')
        self.label_glossary.grid(row=0, column=3, padx=10, pady=(10, 0), sticky='w')
        self.glossary_path_var = tk.StringVar(value=AUTO_GLOSSARY)
        self.glossary_path_entry = ctk.CTkEntry(self.control_panel, textvariable=self.glossary_path_var, state="readonly")
        self.glossary_path_entry.grid(row=4, column=0, padx=10, pady=(0, 10), sticky='ew')

        # Main Actions (Start/Stop/Download)
        self.btn_start = ctk.CTkButton(self.control_panel, text='번역 시작', fg_color='green', hover_color='darkgreen', command=self._start_translation)
        self.btn_start.grid(row=2, column=0, padx=10, pady=10, sticky='ew')
        self.btn_stop = ctk.CTkButton(self.control_panel, text='중단', fg_color='red', hover_color='darkred', command=self._stop_translation, state='disabled')
        self.btn_stop.grid(row=2, column=1, padx=(0, 10), pady=10, sticky='ew')
        self.btn_download = ctk.CTkButton(self.control_panel, text='결과물 다운로드', state='disabled', command=self._download_result)
        self.btn_download.grid(row=2, column=2, padx=10, pady=10, sticky='ew')

        # Progress Bar (Row 3)
        self.progress_bar = ctk.CTkProgressBar(self.control_panel, progress_color="yellow")
        self.progress_bar.grid(row=3, column=0, columnspan=4, padx=10, pady=(0, 10), sticky='ew')
        self.progress_bar.set(0)

        # Chunk Status Label (Row 4)
        self.chunk_status_label = ctk.CTkLabel(self.control_panel, text='준비됨', text_color='gray')
        self.chunk_status_label.grid(row=4, column=0, columnspan=4, padx=10, pady=(0, 10), sticky='w')

        ctk.CTkLabel(self.control_panel, text="새 용어집 이름 (시리즈명)").grid(row=3, column=1, padx=10, sticky="w")
        self.glossary_name_entry = ctk.CTkEntry(self.control_panel, placeholder_text="미입력 시 원본 파일 이름 사용")
        self.glossary_name_entry.grid(row=6, column=0, padx=10, pady=(0, 8), sticky="ew")
        self.btn_glossary_open = ctk.CTkButton(self.control_panel, text="용어집 파일 선택", command=self._choose_glossary_file)
        self.btn_glossary_open.grid(row=6, column=1, padx=5, pady=(0, 8))
        self.btn_glossary_edit = ctk.CTkButton(self.control_panel, text="용어집 검토·편집", command=self._edit_glossary)
        self.btn_glossary_edit.grid(row=6, column=2, padx=5, pady=(0, 8))
        self.btn_terminology = ctk.CTkComboBox(self.control_panel, values=[NO_RULEBOOK], state="readonly", command=self._choose_rulebook)
        self.btn_terminology.grid(row=6, column=3, padx=5, pady=(0, 8))

        # --- [Area 1] Status Panel ---
        self.progress_bar_status = ctk.CTkProgressBar(self.control_panel, progress_color="yellow")
        self.progress_bar_status.grid(row=8, column=0, columnspan=4, padx=10, pady=(10, 5), sticky='ew')
        self.progress_bar_status.stop()
        self.progress_bar_status.configure(mode='determinate')
        self.progress_bar_status.set(0)
        self.current_activity = dict(state='working', label='원문 분석 준비', started=time.monotonic())
        self.chunk_status_label_status = ctk.CTkLabel(self.control_panel, text='준비됨', text_color='gray')
        self.chunk_status_label_status.grid(row=9, column=0, columnspan=4, padx=10, pady=(0, 10), sticky='w')

        # Actions -> file/model -> glossary -> overall -> current request.
        for widget in (self.btn_start, self.btn_stop, self.btn_download):
            widget.grid_configure(row=0)
        for widget in (self.file_label, self.label_model):
            widget.grid_configure(row=1)
        for widget in (self.file_entry, self.btn_browse, self.model_combo):
            widget.grid_configure(row=2)
        self.model_combo.grid_configure(columnspan=1)
        self.label_glossary.grid_configure(row=3, column=0, pady=(0, 0))
        self.glossary_path_entry.grid_configure(row=4, column=0)
        self.glossary_name_entry.grid_configure(row=4, column=1)
        self.btn_glossary_open.grid_configure(row=4, column=2)
        self.btn_glossary_edit.grid_configure(row=4, column=3)
        self.btn_terminology.grid_configure(row=5, column=3)
        self.btn_glossary_clear = ctk.CTkButton(self.control_panel, text="선택 해제 · 자동 추출", command=self._clear_glossary_file)
        self.btn_glossary_clear.grid(row=5, column=2, padx=5, pady=(0, 8))
        settings = {}
        try:
            if UI_SETTINGS_PATH.exists():
                settings = json.loads(UI_SETTINGS_PATH.read_text(encoding='utf-8'))
                if not isinstance(settings, dict):
                    settings = {}
        except (OSError, ValueError):
            pass
        saved_dir = settings.get('glossary_save_dir')
        self.glossary_save_dir_var = tk.StringVar(value=saved_dir if isinstance(saved_dir, str) and saved_dir else str(DEFAULT_GLOSSARY_DIR))
        ctk.CTkLabel(self.control_panel, text='새 용어집 저장 폴더').grid(row=6, column=0, padx=10, sticky='w')
        self.glossary_save_dir_entry = ctk.CTkEntry(self.control_panel, textvariable=self.glossary_save_dir_var, state='readonly')
        self.glossary_save_dir_entry.grid(row=7, column=0, columnspan=2, padx=10, pady=(0, 8), sticky='ew')
        self.btn_glossary_dir = ctk.CTkButton(self.control_panel, text='저장 폴더 선택', command=self._choose_glossary_directory)
        self.btn_glossary_dir.grid(row=7, column=2, padx=5, pady=(0, 8))
        self.rulebook_label = ctk.CTkLabel(self.control_panel, text='공통 용어집: 선택 안 함', anchor='w')
        self.rulebook_label.grid(row=8, column=0, columnspan=2, padx=10, sticky='ew')
        self.btn_rulebook_clear = ctk.CTkButton(self.control_panel, text='공통 용어집 해제', command=self._clear_rulebook)
        self.btn_rulebook_clear.grid(row=8, column=2, padx=5)
        self.btn_rulebook_refresh = ctk.CTkButton(self.control_panel, text='공통 목록 새로고침', command=self._refresh_rulebooks)
        self.btn_rulebook_refresh.grid(row=8, column=3, padx=5)
        self._refresh_rulebooks()
        self.btn_conflicts = ctk.CTkButton(self.control_panel, text='용어 충돌·점검', command=self._show_glossary_conflicts)
        self.btn_conflicts.grid(row=8, column=3, padx=5)
        self.progress_bar_status.grid_configure(row=12)
        self.chunk_status_label_status.grid_configure(row=13)
        self.progress_bar.grid_configure(row=10, pady=(10, 5))
        self.chunk_status_label.grid_configure(row=11)
        self.chunk_status_label.configure(text='전체 번역: 준비됨')
        self.chunk_status_label_status.configure(text='현재 작업: 준비됨')
        self.stage_label = ctk.CTkLabel(self.control_panel, text='현재 단계: 준비', anchor='w')
        self.stage_label.grid(row=9, column=0, columnspan=2, padx=10, sticky='ew')
        self.run_started = None
        self.run_elapsed = 0.0
        self.stage_metrics = ctk.CTkLabel(self.control_panel, text='진행률 0.0% · 이번 실행 00:00:00', anchor='e')
        self.stage_metrics.grid(row=9, column=2, columnspan=2, padx=10, sticky='ew')
        # Dedicated top row keeps the chat shortcut at the upper right.
        for widget in self.control_panel.grid_slaves():
            widget.grid_configure(row=int(widget.grid_info()['row']) + 1)
        self.btn_settings=ctk.CTkButton(self.control_panel,text='설정',command=self._open_settings)
        self.btn_settings.grid(row=int(self.btn_download.grid_info()['row']),column=3,padx=10,pady=10,sticky='e')
        from src.local_chat import open_local_chat
        from src.language_policy import LANGUAGES
        language_bar=ctk.CTkFrame(self.control_panel,fg_color='transparent')
        language_bar.grid(row=0,column=0,columnspan=3,padx=10,pady=5,sticky='w')
        ctk.CTkLabel(language_bar,text='입력 언어').pack(side='left',padx=(0,6))
        self.source_language_combo=ctk.CTkComboBox(language_bar,values=[LANGUAGES[k] for k in ('ja','en','ko','auto')],state='readonly',width=115,command=self._save_language_settings)
        self.source_language_combo.pack(side='left')
        ctk.CTkLabel(language_bar,text=' → 출력 언어').pack(side='left',padx=6)
        self.target_language_combo=ctk.CTkComboBox(language_bar,values=[LANGUAGES[k] for k in ('ko','en','ja')],state='readonly',width=115,command=self._save_language_settings)
        self.target_language_combo.pack(side='left')
        prefs=load_app_settings()
        self.source_language_combo.set(LANGUAGES.get(prefs.get('source_language','ja'),'일본어'))
        self.target_language_combo.set(LANGUAGES.get(prefs.get('target_language','ko'),'한국어'))
        ctk.CTkButton(self.control_panel, text='◧ AI 패널 열기/접기', width=150,
            command=lambda: open_local_chat(self, self.review_model_combo.get())).grid(
                row=0, column=3, padx=10, pady=5, sticky='e')

        # --- [Area 2] Content Panel (3-Panel View) ---
        self.content_panel = ctk.CTkFrame(self)
        self.content_panel.grid(row=2, column=0, padx=20, pady=10, sticky='nsew')
        self.content_panel.grid_columnconfigure((0, 1, 2), weight=1)
        self.content_panel.grid_rowconfigure(1, weight=1)

        # Column 0: 원문
        self.label_source = ctk.CTkLabel(self.content_panel, text='원문', font=('', 14, 'bold'))
        self.label_source.grid(row=0, column=0, padx=10, pady=(10, 0), sticky='w')
        self.text_source = ctk.CTkTextbox(self.content_panel)
        self.text_source.grid(row=1, column=0, padx=10, pady=(0, 10), sticky='nsew')

        # Column 1: 번역본
        self.label_trans = ctk.CTkLabel(self.content_panel, text='번역본', font=('', 14, 'bold'))
        self.label_trans.grid(row=0, column=1, padx=10, pady=(10, 0), sticky='w')
        self.text_trans = ctk.CTkTextbox(self.content_panel)
        self.text_trans.grid(row=1, column=1, padx=10, pady=(0, 10), sticky='nsew')

        # Column 2: logs
        self.label_logs = ctk.CTkLabel(self.content_panel, text='로그', font=('', 14, 'bold'))
        self.label_logs.grid(row=0, column=2, padx=10, pady=(10, 0), sticky='w')
        self.log_display = ctk.CTkTextbox(self.content_panel)
        self.log_display.grid(row=1, column=2, padx=10, pady=(0, 10), sticky='nsew')


        # --- [Area 3] Interaction Panel ---
        self.interaction_panel = ctk.CTkFrame(self)
        self.interaction_panel.grid(row=3, column=0, padx=20, pady=(0, 20), sticky='ew')
        self.interaction_panel.grid_columnconfigure((0, 1, 2), weight=1)

        # Review/edit actions first; output actions on the second row.
        actions = [
            ('번역 검토·수정', self._open_quality_review),
            ('공통 용어집 편집', self._edit_rulebook),
            ('PDF 직접 편집', self._open_pdf_editor),
            ('번역 파일 보기', lambda: self._open_review_file('result')),
            ('검토 기록 보기', lambda: self._open_review_file('report')),
        ]
        self.interaction_panel.grid_columnconfigure((0, 1, 2), uniform='actions')
        for index, (label, callback) in enumerate(actions):
            ctk.CTkButton(self.interaction_panel, text=label, command=callback).grid(
                row=index // 3, column=index % 3, padx=10, pady=8, sticky='ew')
        self.btn_export = ctk.CTkButton(self.interaction_panel, text='내보내기',
                                      state='disabled', command=self._run_manual_export)
        self.btn_export.grid(row=1, column=2, padx=10, pady=8, sticky='ew')

        # Configure Log Tags
        self.log_display._textbox.tag_configure("info", foreground="#ffffff")
        self.log_display._textbox.tag_configure("success", foreground="#2ecc71")
        self.log_display._textbox.tag_configure("error", foreground="#e74c3c")
        self.log_display._textbox.tag_configure("warn", foreground="#f1c40f")
        self.log_display._textbox.tag_configure("integrity", foreground="#c0392b")

    def _open_pdf_editor(self):
        from src.pdf_editor import open_pdf_editor
        try:
            open_pdf_editor(self)
        except Exception as exc:
            show_error('PDF 편집 오류', str(exc), parent=self)

    def _setup_polling(self):
        """Periodically check queues for updates from the background thread."""
        self._poll_queues()

    def _poll_queues(self):
        try:
            self._poll_queues_once()
            self._refresh_run_metrics()
        except Exception as exc:
            self._append_log(f'[WARN] 상태 갱신 실패: {exc}')
        finally:
            self.after(100, self._poll_queues)

    def _refresh_run_metrics(self):
        if self.run_started is not None:
            self.run_elapsed = max(0., time.monotonic() - self.run_started)
            if not self.is_running:
                self.run_started = None
        seconds = int(self.run_elapsed)
        duration = f'{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}'
        percent = min(100., max(0., self.progress_bar.get() * 100))
        self.stage_metrics.configure(text=f'진행률 {percent:.1f}% · 이번 실행 {duration}')

    @staticmethod
    def _validate_progress_message(msg):
        import math
        prefix = msg.split(':', 1)[0]
        if prefix not in ('STAGE_PROGRESS', 'REQUEST_PROGRESS', 'PDF_PROGRESS'):
            return
        event = json.loads(msg.split(':', 1)[1])
        if not isinstance(event, dict):
            raise ValueError('진행률 객체가 필요합니다.')
        for key in ('current', 'total'):
            if type(event.get(key)) is not int or event[key] < 0:
                raise ValueError(f'잘못된 {key}')
        if event['current'] > event['total']:
            raise ValueError('전체 수량보다 큰 진행 수량')
        label_key = 'label' if prefix == 'STAGE_PROGRESS' else 'stage'
        if not isinstance(event.get(label_key), str) or not event[label_key]:
            raise ValueError('단계 이름 누락')
        if prefix == 'REQUEST_PROGRESS':
            if event.get('state') not in ('waiting', 'receiving', 'completed'):
                raise ValueError('잘못된 요청 상태')
            ratio = event.get('ratio')
            if type(ratio) not in (int, float) or not math.isfinite(ratio) or not 0 <= ratio <= 1:
                raise ValueError('잘못된 진행률')
            for key in ('attempt', 'tokens'):
                if type(event.get(key)) is not int or event[key] < 0:
                    raise ValueError(f'잘못된 {key}')

    def _poll_queues_once(self):
        # 1. Process Logs
        while not self.log_queue.empty():
            msg = self.log_queue.get()
            try:
                self._validate_progress_message(msg)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                self._append_log(f'[WARN] 잘못된 진행률 메시지를 건너뜁니다: {exc}')
                continue
            if msg == "TASK_FINISHED":
                self._on_task_finished()
            elif msg.startswith("STAGE_PROGRESS:"):
                self._set_stage_progress(json.loads(msg.split(':', 1)[1]))
            elif msg.startswith("REQUEST_PROGRESS:"):
                self._set_request_progress(json.loads(msg.split(":", 1)[1]))
            elif msg.startswith("PDF_PROGRESS:"):
                event = json.loads(msg.split(':', 1)[1])
                total, current = event['total'], event['current']
                label = event['stage'] + (f" · {current}/{total}페이지 완료" if total else '')
                self.current_activity = dict(state='working', label=label, started=time.monotonic())
                self.progress_bar_status.stop()
                self.progress_bar_status.configure(mode='determinate' if total else 'indeterminate')
                if total:
                    self.progress_bar_status.set(current / total)
                else:
                    self.progress_bar_status.start()
            elif msg.startswith("WORK_STAGE:"):
                label = msg.split(':', 1)[1]
                if label.startswith(('1차', '2차', '3차')):
                    self.stage_label.configure(text='현재 단계: ' + label)
                    self.progress_bar.set(0)
                    self.chunk_status_label.configure(text='전체 진행: ' + label)
                elif '저장' in label:
                    self.stage_label.configure(text='현재 단계: 결과 파일 생성 및 검증')
                self.progress_bar_status.stop()
                self.current_activity = dict(state='working', label=msg.split(':', 1)[1], started=time.monotonic())
                self.progress_bar_status.configure(mode='indeterminate')
                self.progress_bar_status.start()
            elif msg.startswith("GLOSSARY_READY:"):
                try:
                    info = json.loads(msg.split(":", 1)[1])
                    if info.get("path") and info.get('mode') != 'auto':
                        self._refresh_glossaries(info["path"])
                    self._append_log(f"[정보] 적용 용어 {info['terms']}개, 추출 검토 후보 {info['review_count']}건")
                except (ValueError, KeyError) as exc:
                    self._append_log(f"[WARN] 용어집 상태 표시 실패: {exc}")
            elif msg.startswith("TOTAL_CHUNKS:"):
                try:
                    self.total_chunks = int(msg.split(":")[1])
                    self.progress_completed_chunks = set()
                    self.completed_chunks_count = 0
                    self.chunk_status_label.configure(text=f"전체 번역: 0/{self.total_chunks}청크 완료 · 용어집 준비 중")
                    if self.total_chunks > 0:
                        self.progress_bar.set(self.completed_chunks_count / self.total_chunks)
                except (ValueError, IndexError):
                    pass
            elif msg.startswith("CHUNK_COMPLETED:"):
                try:
                    idx = int(msg.split(":")[1]) - 1
                    if idx not in self.progress_completed_chunks:
                        self.progress_completed_chunks.add(idx)
                        self.completed_chunks_count = len(self.progress_completed_chunks)
                        if self.total_chunks > 0:
                            self.progress_bar.set(self.completed_chunks_count / self.total_chunks)
                        self.chunk_status_label.configure(text=f"전체 번역: {self.completed_chunks_count}/{self.total_chunks}청크 완료")
                except (ValueError, IndexError):
                    pass
                self._append_log(msg)
            elif msg.startswith("PROGRESS_BOUNDARIES:"):
                try:
                    _, start, end = msg.split(":")
                    self.current_start_progress = float(start)
                    self.current_end_progress = float(end)
                except (ValueError, IndexError):
                    pass
            elif "Translating chunk" in msg:
                match = re.search(r"Translating chunk (\d+)/(\d+)\.\.\.", msg)
                if match:
                    current_idx = match.group(1)
                    total_idx = match.group(2)
                    if self.chunk_status_label:
                        self.chunk_status_label.configure(text=f"전체 번역: {self.completed_chunks_count}/{total_idx}청크 완료")
                self._append_log(msg)
            elif "[Integrity Check]" in msg:
                self._append_log_with_color(msg, "integrity")
            elif "[SUCCESS]" in msg:
                self._append_log_with_color(msg, "success")
            elif "[ERROR]" in msg:
                self._append_log_with_color(msg, "error")
            elif "[WARN]" in msg:
                self._append_log_with_color(msg, "warn")
            elif "[INFO]" in msg:
                self._append_log_with_color(msg, "info")
            else:
                self._append_log(msg)

        # Legacy numeric callbacks describe overall pipeline milestones, not
        # current-request progress. Structured log events keep ordering intact.
        while not self.progress_queue.empty():
            self.progress_queue.get()
        self._refresh_activity_label()

        # 3. Process Translated Text
        while not self.text_queue.empty():
            text_data = self.text_queue.get()
            if isinstance(text_data, tuple):
                text, is_replace = text_data
                if is_replace:
                    self.text_trans.delete("1.0", "end")
                    self.text_trans.insert("1.0", text)
                else:
                    self.text_trans.insert("end", text)
            else:
                # Fallback for backward compatibility
                self.text_trans.delete("1.0", "end")
                self.text_trans.insert("1.0", text_data)
            self.text_trans.see("end")

        # 4. Process Results
        while not self.result_queue.empty():
            res = self.result_queue.get()
            if res['type'] == 'image_page_review':
                self._show_image_page_review(res)
                continue
            if res['type'] == 'final_review':
                self._show_final_review(res)
                continue
            if res['type'] == 'glossary_review':
                self._show_glossary_review(res)
                continue
            self.progress_bar_status.stop()
            self.progress_bar_status.configure(mode='determinate')
            self.current_activity = None
            self.stage_label.configure(text='현재 단계: ' + {'success': '작업 완료', 'cancelled': '중단됨', 'error': '오류로 중단됨'}.get(res['type'], '종료'))
            self.chunk_status_label_status.configure(text={'success': '현재 작업: 완료', 'cancelled': '현재 작업: 중단됨', 'error': '현재 작업: 오류로 중단됨'}.get(res['type'], '현재 작업: 종료'))
            if res['type'] == 'success':
                self.progress_bar.set(1)
                self.result_path = res['path']
                self.progress_bar_status.set(1)
                self._update_button_states("completed")
                warnings = len(self.engine.glossary_warnings) if self.engine else 0
                self.chunk_status_label.configure(text=f"저장 완료 — 용어 {warnings}건 확인 필요" if warnings else "저장 및 검증 완료")
                output_warnings = getattr(self.engine, 'output_warnings', []) if self.engine else []
                if output_warnings:
                    self.chunk_status_label.configure(text=f'결과 저장 완료 — 부가 작업 경고 {len(output_warnings)}건, 로그 확인')
            elif res['type'] == 'cancelled':
                self.result_path = None
                self._update_button_states("idle")
                self.chunk_status_label.configure(text="중단됨 — 번역 시작을 누르면 이어서 진행")
                self._append_log(res['message'])
            elif res['type'] == 'error':
                self.result_path = None
                show_error("Error", res['message'])
                self._update_button_states("error")
                if self.chunk_status_label:
                    self.chunk_status_label.configure(text="에러 발생")

    def _set_stage_progress(self, event):
        current, total = event['current'], event['total']
        self.current_activity = None
        self.progress_bar_status.stop()
        self.progress_bar_status.configure(mode='determinate')
        self.progress_bar_status.set(0 if current < total else 1)
        self.chunk_status_label_status.configure(text='현재 작업: 다음 파트 준비' if current < total else '현재 작업: 처리 완료' if total else '현재 작업: 대상 없음')
        self.stage_label.configure(text='현재 단계: ' + event['label'])
        self.progress_bar.set(current / total if total else 1)
        self.chunk_status_label.configure(text=f"전체 진행 · {event['label']}: {current}/{total}파트 처리" if total else f"전체 진행 · {event['label']}: 대상 없음")

    def _set_request_progress(self, event):
        now = time.monotonic()
        previous = self.current_activity or {}
        event['started'] = now if event['state'] == 'waiting' else previous.get('started', now)
        event['last_response'] = None if event['state'] == 'waiting' else now if event['state'] == 'receiving' else previous.get('last_response')
        self.current_activity = event
        self.progress_bar_status.stop()
        self.progress_bar_status.configure(mode='determinate')
        self.progress_bar_status.set(event['ratio'])
        self._refresh_activity_label()

    def _refresh_activity_label(self):
        event = self.current_activity
        if not event or not self.is_running:
            return
        now = time.monotonic()
        elapsed = int(now - event['started'])
        pulse = '·' * (int(now) % 3 + 1)
        if event['state'] == 'working':
            text = f"{event['label']} {pulse} · 경과 {elapsed}초"
        else:
            stage = {'glossary': '용어집 추출', 'review': '원문 대조', 'repair': '문제 수정', 'layout': '배치 조정'}.get(event['stage'], '청크 번역')
            label = f"{stage} {event['current']}/{event['total']} · 시도 {event['attempt']}"
            if event.get('parts'):
                label += f" · 세부 {event['part']}/{event['parts']}"
            if event['state'] == 'waiting':
                text = f"{label} · 모델 응답 대기 {pulse} · 경과 {elapsed}초"
            elif event['state'] == 'completed':
                text = f"{label} · 100% · 응답 검증 완료"
            else:
                quiet = int(now - event['last_response'])
                received = f"응답 {event['tokens']}조각" if event['tokens'] else '모델 추론 신호 수신'
                text = (f"{label} · 예상 {event['ratio']:.0%} · {received}"
                        f" · 경과 {elapsed}초 · 마지막 수신 {quiet}초 전 {pulse}")
        self.chunk_status_label_status.configure(text=text)

    # --- Action Methods ---

    def _on_task_finished(self):
        self.is_running = False
        # Result handling sets completed/error/cancelled state.

    def _append_log(self, msg):
        record_event(msg, 'gui')
        if self.log_display:
            from datetime import datetime
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_display.insert("end", f"[{timestamp}] {msg}\n")
            self.log_display.see("end")

    def _append_log_with_color(self, msg, color_type):
        record_event(msg, 'gui')
        if self.log_display:
            from datetime import datetime
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_display.insert("end", f"[{timestamp}] {msg}\n", color_type)
            self.log_display.see("end")

    def _setup_drop_targets(self):
        self.file_drop_enabled = False
        try:
            from tkinterdnd2 import DND_FILES, TkinterDnD
            TkinterDnD._require(self)
            def register(widget, kind):
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind('<<Drop>>', lambda event: self._drop_file(event, kind))
                for child in widget.winfo_children():
                    register(child, kind)
            for kind, widgets in (
                ('document', (self.file_entry, self.file_label, self.btn_browse)),
                ('scenario', (self.glossary_path_entry, self.btn_glossary_open)),
                ('rulebook', (self.btn_terminology, self.rulebook_label)),
            ):
                for widget in widgets:
                    register(widget, kind)
            self.file_drop_enabled = True
            self.file_entry.configure(placeholder_text='PDF / DOCX / TXT / XLSX 파일을 여기에 놓으세요')
            self.btn_glossary_open.configure(text='용어집 선택 / JSON 놓기')
        except (ImportError, tk.TclError, RuntimeError) as exc:
            self._append_log(f'[WARN] 파일 끌어놓기를 사용할 수 없습니다. 파일 선택 버튼을 사용하세요: {exc}')

    def _drop_file(self, event, kind):
        if self.is_running:
            return 'refuse_drop'
        try:
            paths = self.tk.splitlist(event.data)
            if len(paths) != 1:
                raise ValueError('파일을 한 번에 하나씩 놓아 주세요.')
            path = Path(paths[0]).resolve()
            suffixes = ('.pdf', '.docx', '.txt', '.xlsx') if kind == 'document' else ('.json',)
            if not path.is_file() or path.suffix.lower() not in suffixes:
                raise ValueError(f'이 영역에는 {", ".join(suffixes)} 파일을 놓아 주세요.')
            if kind == 'document':
                self._apply_input_file(str(path))
            elif kind == 'scenario':
                self._apply_glossary_file(str(path))
            elif kind == 'rulebook':
                self._apply_rulebook_file(str(path))
            else:
                raise ValueError('지원하지 않는 파일 영역입니다.')
            return 'copy'
        except (OSError, ValueError, tk.TclError) as exc:
            show_error('파일 끌어놓기 실패', str(exc), parent=self)
            return 'refuse_drop'

    def _browse_file(self):
        if self.is_running:
            return
        file_path = ask_open_file(parent=self, filetypes=[('Supported files', '*.pdf *.docx *.txt *.xlsx'), ('All files', '*.*')])
        if file_path:
            self._apply_input_file(file_path)

    def _apply_input_file(self, file_path):
        if self.is_running:
            return
        from src.work_isolation import local_input
        file_path = local_input(file_path)
        self.input_path = file_path
        self.input_dir = os.path.dirname(os.path.abspath(file_path))
        self.glossary_save_dir_var.set(os.path.join(self.input_dir, 'outputs'))
        self.current_base_name = os.path.splitext(os.path.basename(file_path))[0]
        self.file_entry.delete(0, 'end')
        self.file_entry.insert(0, file_path)
        self.file_label.configure(text=os.path.basename(file_path), text_color='white')

        self.result_path = None
        self.target_output_dir = os.path.join(self.input_dir, "outputs", "translated", self.current_base_name)
        self.intermediate_md_path = self.input_path
        self._update_button_states("idle")
        try:
            parser = DocParser()
            elements = parser.parse_to_elements(file_path, extract_images=False)
            content = "\n\n".join(e.content for e in elements if e.element_type != ElementType.IMAGE)
            self.text_source.delete("1.0", "end")
            self.text_source.insert("1.0", content)
            for issue in parser.review_issues:
                self._append_log(f"[WARN] {issue.get('page') or '-'}페이지: {issue['reason']}")
        except Exception as exc:
            self._append_log(f"[ERROR] 원문 미리보기 실패: {exc}")

    def _start_translation(self):
        if self.is_running:
            return
        if not self.input_path:
            messagebox.showwarning('Warning', '파일을 먼저 선택해주세요.')
            return

        try:self.run_settings=load_app_settings()
        except (OSError,ValueError) as exc:
            show_error('시작 전 확인',str(exc),parent=self);return
        if getattr(self,'pending_settings',False):
            self._apply_app_settings(self.run_settings,getattr(self,"pending_models",None))
            self.pending_settings=False
        from src.run_preflight import plan_models,check_files
        selected=self._selected_glossary_path()
        if selected==AUTO_GLOSSARY:selected=None
        destination=Path(self.input_path).parent/'outputs'/'translated'/Path(self.input_path).stem
        try:
            check_files(self.input_path,destination,selected,self.rulebook_path)
            plan,adjustments=plan_models(get_ollama_models(),
                {'translation':self.model_combo.get(),'glossary':self.glossary_model_combo.get(),
                 'review':self.review_model_combo.get(),'image':self.run_settings.get('image_analysis_model','qwen3-vl:8b')},
                automatic=self.run_settings.get('auto_model_roles',True),
                needs_glossary=selected is None and self._language_code(self.target_language_combo.get())=='ko',
                needs_image=Path(self.input_path).suffix.lower()=='.pdf' and self.run_settings.get('image_overlay_enabled',True))
        except (OSError,ValueError) as exc:
            show_error('시작 전 확인',str(exc),parent=self);return
        self.run_settings['image_analysis_model']=plan.get('image','')
        self.glossary_model_combo.set(plan['glossary'])
        self.review_model_combo.set(plan['review'])
        self.run_started = time.monotonic()
        self.run_elapsed = 0.0
        self.is_running = True
        self.current_base_name = os.path.splitext(os.path.basename(self.input_path))[0]
        self.target_output_dir = str(destination)
        self.use_local_mode = True
        self.result_path = None
        self.intermediate_md_path = self.input_path
        # Keep per-document checkpoints; never delete a shared outputs directory.

        self._update_button_states("running")
        self.stage_label.configure(text='현재 단계: 준비 및 용어집 확인')
        self.progress_bar.set(0)
        self.progress_bar_status.stop()
        self.progress_bar_status.configure(mode='determinate')
        self.progress_bar_status.set(0)
        self.current_activity = dict(state='working', label='원문 분석 준비', started=time.monotonic())
        self.total_chunks = 0
        self.completed_chunks_count = 0
        if self.chunk_status_label:
            self.chunk_status_label.configure(text="번역 시작 중...")
        self.text_trans.delete('1.0', 'end')
        self.log_display.delete('1.0', 'end')
        for adjustment in adjustments:self._append_log('[정보] 보조 모델 자동 배정: '+adjustment)
        self._append_log(f'[정보] 시작 전 점검 완료 · 본문 {plan["translation"]} · 용어집 {plan["glossary"]} · 검수 {plan["review"]}')
        if (destination/'regions.json').exists():
            self._append_log('[정보] 기존 작업 기록 발견 · 원문·설정이 일치하는 완료 구간과 사용자 수정을 재사용합니다.')

        self.completed_chunks = []

        self.selected_model = self.model_combo.get()
        self.selected_glossary = self._selected_glossary_path()
        if self.selected_glossary == AUTO_GLOSSARY:
            self.selected_glossary = None

        # Initialize engine and thread
        try:
            self.engine = TranslationEngine(ollama_model=self.selected_model,
                source_language=self._language_code(self.source_language_combo.get()),
                target_language=self._language_code(self.target_language_combo.get()),
                review_model=plan['review'],
                glossary_model=plan['glossary'],
                glossary_dir=self.glossary_save_dir_var.get(),
                rulebook_path=self.rulebook_path,
                glossary_path=self._selected_glossary_path(),
                glossary_name=self.glossary_name_entry.get().strip() or None,
                second_pass_model=load_app_settings().get('second_pass_model') or None,
                second_pass_apply=bool(load_app_settings().get('second_pass_apply')))
            self.engine.parser.image_analysis_settings=dict(self.run_settings)
            write_json_atomic(destination/'run_preflight.json',{'status':'ready','models':plan,'automatic_adjustments':adjustments})
        except Exception as exc:
            self.is_running = False
            self._update_button_states("error")
            show_error("실행 준비 오류", str(exc))
            return

        thread = threading.Thread(
            target=self._run_engine_wrapper,
            args=(self.engine, self.input_path, self.target_output_dir, self.use_local_mode),
            daemon=True
        )
        thread.start()
        self._append_log(f'[INFO] Starting translation: {os.path.basename(self.input_path)}')
    def _wait_glossary_review(self, engine, path):
        event = threading.Event()
        request = {'type': 'glossary_review', 'path': path, 'event': event, 'result': None, 'engine': engine}
        self.result_queue.put(request)
        while not event.wait(.1):
            engine._check_cancel()
        engine._check_cancel()
        return request['result']

    def _wait_image_page_review(self, engine, issues):
        request = {'type': 'image_page_review', 'engine': engine, 'issues': issues,
                   'event': threading.Event(), 'result': False}
        self.result_queue.put(request)
        while not request['event'].wait(.1):
            engine._check_cancel()
        engine._check_cancel()
        return request['result']

    def _show_image_page_review(self, request):
        try:
            if request['engine'].cancel_event.is_set():
                return
            pages = ', '.join(str(i['page']) for i in request['issues'])
            request['result'] = messagebox.askokcancel('이미지 페이지 확인',
                f'{pages}페이지에는 추출 가능한 텍스트가 없습니다.\n\n'
                '확인: 해당 페이지는 번역하지 않고 원본 그대로 유지하며 나머지 번역을 진행합니다.\n'
                '취소: 번역 작업을 중단합니다.', parent=self)
        finally:
            request['event'].set()

    def _show_glossary_review(self, request):
        if request['engine'].cancel_event.is_set():
            request['event'].set()
            return
        self.progress_bar_status.stop()
        self.current_activity = None
        self.chunk_status_label_status.configure(text='용어집 검토 대기 — 저장 후 번역 진행을 선택하세요')
        def finish(path=None):
            if not request['event'].is_set():
                request['result'] = path
                request['event'].set()
        try:
            window = GlossaryEditor(self, request['path'], on_saved=self._refresh_glossaries,
                on_continue=finish, on_cancel=finish)
            def check_cancel():
                if not window.winfo_exists():
                    return
                if request['engine'].cancel_event.is_set():
                    finish()
                    window.destroy()
                else:
                    window.after(200, check_cancel)
            window.after(200, check_cancel)
        except Exception as exc:
            finish()
            show_error('용어집 검토 창 오류', str(exc))

    def _wait_final_review(self, engine, path, issues):
        request = {'type': 'final_review', 'engine': engine, 'path': path,
                   'issues': issues, 'event': threading.Event(), 'result': None}
        self.result_queue.put(request)
        while not request['event'].wait(.1):
            engine._check_cancel()
        engine._check_cancel()
        return request['result']

    def _show_final_review(self, request):
        from src.translation_review import TranslationReviewWindow
        if request['engine'].cancel_event.is_set():
            request['event'].set()
            return
        self.progress_bar_status.stop()
        self.current_activity = None
        self.chunk_status_label_status.configure(text='최종 검토 대기 — 수정 후 결과 생성을 선택하세요')
        def finish(action):
            if action == 'generate':
                snapshot = json.loads(Path(request['path']).read_text(encoding='utf-8'))
                if snapshot.get('output_format') != 'xlsx':
                    source = Path(snapshot['source_file'])
                    prefs=getattr(self,'run_settings',None) or load_app_settings()
                    extension='.'+prefs.get('default_output_format','pdf')
                    location={}
                    if prefs.get('output_policy','원본 옆 outputs')=='원본 옆 outputs':
                        location['initialdir']=str(source.parent/'outputs')
                    elif prefs.get('output_policy')=='지정 폴더':location['initialdir']=prefs.get('output_directory')
                    from src.exporter import translated_filename
                    destination = filedialog.asksaveasfilename(parent=window,
                        title='출력 형식 및 저장 위치 선택', defaultextension=extension,
                        initialfile=translated_filename(source, extension), **location,
                        filetypes=[('PDF', '*.pdf'), ('텍스트', '*.txt'), ('Word 문서', '*.docx')], confirmoverwrite=True)
                    if not destination:
                        return False
                    if Path(destination).suffix.lower() not in ('.pdf', '.txt', '.docx'):
                        show_error('출력 형식 오류', 'PDF, TXT, DOCX 중 선택해 주세요.', parent=window)
                        return False
                    if Path(destination).resolve() == source.resolve():
                        show_error('저장 위치 오류', '원본과 다른 파일을 선택해 주세요.', parent=window)
                        return False
                    request['engine'].review_output_path = destination
            request['result'] = action
            request['event'].set()
        try:
            window = TranslationReviewWindow(self, request['path'], on_action=finish, issues=request['issues'])
            def check_cancel():
                if not window.winfo_exists():
                    return
                if request['engine'].cancel_event.is_set():
                    finish(None);window.destroy()
                else:
                    window.after(200, check_cancel)
            window.after(200, check_cancel)
        except Exception as exc:
            finish(None)
            show_error('최종 검토 창 오류', str(exc))

    def _run_engine_wrapper(self, engine, input_path, output_dir, use_local_mode):
        """Wrapper to handle engine execution in a background thread."""
        engine.source_review_enabled = True
        engine.glossary_review_callback = lambda path: self._wait_glossary_review(engine, path)
        engine.final_review_callback = lambda path, issues: self._wait_final_review(engine, path, issues)
        engine.image_page_review_callback = lambda issues: self._wait_image_page_review(engine, issues)
        try:
            def engine_log_callback(msg: str, progress: float = None):
                self.log_queue.put(msg)
                if progress is not None:
                    self.progress_queue.put(progress)

            def engine_text_callback(text_data: tuple[str, bool]):
                self.text_queue.put(text_data)

            result_path = engine.translate_document(
                input_file_path=input_path,
                output_dir=output_dir,
                use_local_output=use_local_mode,
                log_callback=engine_log_callback,
                text_callback=engine_text_callback
            )
            self.result_queue.put({'type': 'success', 'path': result_path})
            self.log_queue.put(f"[SUCCESS] Translation complete: {result_path}")
        except TranslationCancelled as e:
            self.result_queue.put({'type': 'cancelled', 'message': str(e)})
        except LayoutReviewRequired as e:
            self.log_queue.put(f"[WARN] PDF 검토 필요로 번역을 중단했습니다: {e}")
            self.result_queue.put({'type': 'error', 'message': str(e)})
        except XlsxLinkReviewRequired as e:
            self.log_queue.put(f"[WARN] {e}")
            self.result_queue.put({'type': 'error', 'message': str(e)})
        except (FileNotFoundError, PermissionError) as e:
            self.log_queue.put(f"[ERROR] File access error during translation: {e}")
            self.result_queue.put({'type': 'error', 'message': f"파일 접근 오류: {e}"})
        except OSError as e:
            self.log_queue.put(f"[ERROR] OS error during translation: {e}")
            self.result_queue.put({'type': 'error', 'message': f"시스템 오류: {e}"})
        except Exception as e:
            import traceback
            self.log_queue.put(f"[ERROR] Translation crashed: {e}\n{traceback.format_exc()}")
            self.result_queue.put({'type': 'error', 'message': f"번역 중 예기치 않은 오류가 발생했습니다: {e}"})
        finally:
            self.log_queue.put("TASK_FINISHED")

    def _stop_translation(self):
        if self.engine:
            self.engine.request_stop()
        self.btn_stop.configure(state="disabled")
        self._append_log("[WARN] 중단 요청됨. 현재 응답 수신 또는 페이지 검증에서 중단합니다.")

    def _update_button_states(self, mode: str):
        """
        Centralized method to manage the enabled/disabled state of all control buttons.
        Modes: 'idle', 'running', 'completed', 'error'
        """
        self.btn_terminology.configure(state="disabled" if mode == "running" else "readonly")
        self.btn_rulebook_refresh.configure(state="disabled" if mode == "running" else "normal")
        self.btn_rulebook_clear.configure(state="disabled" if mode == "running" else "normal")
        self.btn_browse.configure(state="disabled" if mode == "running" else "normal")
        self.model_combo.configure(state="disabled" if mode == "running" else "readonly")
        self.glossary_model_combo.configure(state="readonly" if mode != "running" and self._selected_glossary_path() is None and not getattr(self,'auto_model_roles',True) else "disabled")
        self.review_model_combo.configure(state='disabled' if mode == 'running' or getattr(self,'auto_model_roles',True) else 'readonly')
        self.btn_glossary_dir.configure(state="disabled" if mode == "running" or self._selected_glossary_path() is not None else "normal")
        self.btn_glossary_clear.configure(state="disabled" if mode == "running" else "normal")
        self.btn_glossary_open.configure(state="disabled" if mode == "running" else "normal")
        self.btn_glossary_edit.configure(state="disabled" if mode == "running" else "normal")
        self.glossary_name_entry.configure(state="normal" if mode != "running" and self._selected_glossary_path() is None else "disabled")
        if mode == "idle":
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_download.configure(state="disabled")
            self.btn_export.configure(state="disabled")
        elif mode == "running":
            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal")
            self.btn_download.configure(state="disabled")
            self.btn_export.configure(state="disabled")
        elif mode == "completed":
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_download.configure(state="normal")
            self.btn_export.configure(state="normal")
        elif mode == "error":
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_download.configure(state="disabled")
            self.btn_export.configure(state="disabled")
            if self.chunk_status_label:
                self.chunk_status_label.configure(text="에러 발생")

    def _refresh_rulebooks(self):
        if self.is_running:
            return
        self.rulebook_files = {p.name: str(p.resolve()) for p in sorted(
            RULEBOOK_DIR.glob('*.json'), key=lambda p: p.name.casefold()) if p.is_file()}
        if self.rulebook_path and Path(self.rulebook_path).is_file() and self.rulebook_path not in self.rulebook_files.values():
            self.rulebook_files[f'외부: {self.rulebook_path}'] = self.rulebook_path
        self.btn_terminology.configure(values=[NO_RULEBOOK, *self.rulebook_files])
        selected = next((name for name, path in self.rulebook_files.items() if path == self.rulebook_path), None)
        if selected:
            self.btn_terminology.set(selected)
        else:
            self._clear_rulebook()

    def _choose_rulebook(self, selection=None):
        if self.is_running:
            return
        selection = selection or self.btn_terminology.get()
        if selection == NO_RULEBOOK:
            self._clear_rulebook()
            return
        path = self.rulebook_files.get(selection)
        try:
            if not path:
                raise ValueError('목록에서 용어집을 선택해 주세요.')
            self._apply_rulebook_file(path)
        except (OSError, ValueError) as exc:
            self._refresh_rulebooks()
            show_error('공통 용어집 읽기 실패', str(exc))

    def _apply_rulebook_file(self, path):
        if self.is_running:
            return
        GlossaryLoader().load(path)
        self.rulebook_path = str(Path(path).resolve())
        self._refresh_rulebooks()
        self.rulebook_label.configure(text=f'공통 용어집: {Path(path).name}')

    def _clear_rulebook(self):
        if not self.is_running:
            self.rulebook_path = None
            self.btn_terminology.set(NO_RULEBOOK)
            self.rulebook_label.configure(text=NO_RULEBOOK)

    def _show_glossary_conflicts(self):
        path = Path(self.target_output_dir or '.') / 'glossary_conflicts.json'
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                lines = [f"{x['source']}: 공통={x['rulebook_target']} / 시리즈={x['series_target']} → 적용={x['applied_target']}"
                         for x in data['conflicts']]
                window = ctk.CTkToplevel(self)
                window.title('공통·시리즈 용어 충돌')
                window.geometry('800x400')
                text = ctk.CTkTextbox(window)
                text.pack(fill='both', expand=True, padx=12, pady=12)
                text.insert('1.0', '\n'.join(lines) or '용어 충돌 없음')
                text.configure(state='disabled')
            except (OSError, ValueError, KeyError) as exc:
                show_error('충돌 기록 읽기 실패', str(exc))
        self._show_terminology_review()

    def _choose_glossary_directory(self):
        if self.is_running or self._selected_glossary_path() is not None:
            return
        folder = filedialog.askdirectory(title='새 용어집 저장 폴더 선택',
                                         initialdir=self.glossary_save_dir_var.get(), mustexist=True)
        if not folder:
            return
        try:
            selected = Path(folder).resolve()
            if not selected.is_dir():
                raise ValueError('존재하는 폴더를 선택해 주세요.')
            settings = json.loads(UI_SETTINGS_PATH.read_text(encoding='utf-8')) if UI_SETTINGS_PATH.exists() else {}
            if not isinstance(settings, dict):
                raise ValueError('저장된 화면 설정 파일 형식이 잘못되었습니다.')
            settings['glossary_save_dir'] = str(selected)
            write_json_atomic(UI_SETTINGS_PATH, settings)
            self.glossary_save_dir_var.set(str(selected))
        except (OSError, ValueError) as exc:
            show_error('저장 폴더 설정 실패', str(exc))

    def _selected_glossary_path(self):
        return self.external_glossary_path

    def _glossary_selection_changed(self, _selection=None):
        automatic = self._selected_glossary_path() is None and not self.is_running
        self.glossary_model_combo.configure(state="readonly" if automatic and not getattr(self,'auto_model_roles',True) else "disabled")
        self.glossary_name_entry.configure(state="normal" if automatic else "disabled")
        self.btn_glossary_dir.configure(state="normal" if automatic else "disabled")

    def _refresh_glossaries(self, selected_path=None):
        if selected_path:
            self.external_glossary_path = str(Path(selected_path).resolve())
        self.glossary_path_var.set(self.external_glossary_path or AUTO_GLOSSARY)
        self._glossary_selection_changed()

    def _clear_glossary_file(self):
        if self.is_running:
            return
        self.external_glossary_path = None
        self._refresh_glossaries()

    def _choose_glossary_file(self):
        if self.is_running:
            return
        path = ask_open_file(parent=self, title="시리즈 용어집 선택", filetypes=[("JSON 용어집", "*.json")])
        if path:
            try:
                self._apply_glossary_file(path)
            except (OSError, ValueError) as exc:
                show_error("용어집 읽기 실패", str(exc))

    def _apply_glossary_file(self, path):
        from src.work_isolation import local_input
        path = local_input(path)
        if self.is_running:
            return
        GlossaryLoader().load(path)
        self._refresh_glossaries(path)

    def _edit_glossary(self):
        path = self._selected_glossary_path()
        if not path:
            messagebox.showinfo("용어집", "번역 시작 시 먼저 용어집을 추출·저장합니다. 기존 용어집을 선택하면 바로 편집할 수 있습니다.")
            return
        try:
            GlossaryLoader().load(path)
            GlossaryEditor(self, path, on_saved=self._refresh_glossaries)
        except (OSError, ValueError) as exc:
            show_error("용어집 편집 실패", str(exc))

    def _edit_rulebook(self):
        if self.is_running:
            return
        if not self.rulebook_path:
            messagebox.showinfo('공통 용어집', '공통 용어집을 먼저 선택해 주세요.')
            return
        def saved(path):
            self.rulebook_path = path
            self._refresh_rulebooks()
            if not self.rulebook_path:
                messagebox.showinfo('공통 용어집 저장', f'파일을 저장했습니다. 공통 목록에서 사용하려면 {RULEBOOK_DIR} 폴더에 저장해 주세요.')
        try:
            GlossaryEditor(self, self.rulebook_path, on_saved=saved)
        except (OSError, ValueError) as exc:
            show_error('편집 오류', str(exc))

    def _open_quality_review(self):
        if self.is_running:
            return
        from src.translation_review import TranslationReviewWindow, find_review_records
        try:
            matches = find_review_records(self.input_path, self.target_output_dir) if self.input_path else []
        except OSError as exc:
            show_error('검토 기록 검색 오류', str(exc))
            return
        path = matches[0] if len(matches) == 1 else None
        if len(matches) > 1:
            chooser = ctk.CTkToplevel(self)
            chooser.title('이 문서의 검토 기록 선택')
            chooser.geometry('760x320')
            ctk.CTkLabel(chooser, text='일치하는 기록이 여러 개입니다. 이어서 검토할 기록을 선택하세요.').pack(pady=10)
            frame = ctk.CTkScrollableFrame(chooser)
            frame.pack(fill='both', expand=True, padx=10, pady=10)
            def open_match(candidate):
                try:
                    TranslationReviewWindow(self, candidate, on_regenerate=self._regenerate_review)
                    chooser.destroy()
                except (OSError, ValueError, KeyError) as exc:
                    show_error('검토 기록 오류', str(exc))
            for candidate in matches:
                ctk.CTkButton(frame, text=str(candidate.parent), command=lambda p=candidate: open_match(p)).pack(fill='x', pady=4)
            return
        if path is None:
            selected = ask_open_file(parent=self, title='번역 검토 기록 선택', filetypes=[('번역 영역 기록', '*.json')])
            if not selected:
                return
            path = Path(selected)
        try:
            TranslationReviewWindow(self, path, on_regenerate=self._regenerate_review)
        except (OSError, ValueError, KeyError) as exc:
            show_error('검토 기록 오류', str(exc))

    def _regenerate_review(self, path, data):
        from src.work_isolation import require_local
        require_local(path)
        if self.is_running:
            return
        source = data.get('source_file')
        if not source or not Path(source).is_file():
            replacement = ask_open_file(parent=self, title='이름·위치가 변경된 원본 선택',
                                        filetypes=[('원본 문서', '*.pdf *.docx *.txt *.xlsx')])
            if not replacement:return False
            from src.translation_review import rebind_source
            data = rebind_source(path, data, replacement)
            source = data['source_file']
        from src.run_preflight import plan_models,check_files
        settings=load_app_settings()
        check_files(source,Path(path).parent,data.get('glossary_path'),data.get('rulebook_path'))
        plan,adjustments=plan_models(get_ollama_models(),
            {'translation':data['model'],'review':self.review_model_combo.get(),
             'glossary':self.glossary_model_combo.get(),'image':settings.get('image_analysis_model','qwen3-vl:8b')},
            automatic=settings.get('auto_model_roles',True),needs_glossary=False,
            needs_image=Path(source).suffix.lower()=='.pdf' and settings.get('image_overlay_enabled',True))
        self.run_settings=dict(settings,image_analysis_model=plan.get('image',''))
        for adjustment in adjustments:self._append_log('[정보] 보조 모델 자동 배정: '+adjustment)
        engine = TranslationEngine(ollama_model=data['model'],
            source_language=data.get('source_language','auto'),target_language=data.get('target_language','ko'),
            review_model=plan['review'],
            glossary_path=data.get('glossary_path'), rulebook_path=data.get('rulebook_path'),
            auto_glossary=False)
        engine.parser.image_analysis_settings=dict(self.run_settings)
        self.engine = engine
        self.input_path, self.input_dir = source, str(Path(source).parent)
        self.current_base_name = Path(source).stem
        self.target_output_dir = str(Path(path).parent)
        self.run_started = time.monotonic()
        self.run_elapsed = 0.0
        self.is_running = True
        self._update_button_states('running')
        threading.Thread(target=self._run_engine_wrapper,
            args=(engine, source, self.target_output_dir, True), daemon=True).start()

    def _show_terminology_review(self):
        path = Path(self.target_output_dir) / "terminology_review.json"
        if not self.target_output_dir or not path.is_file():
            messagebox.showinfo("용어 점검", "아직 번역 용어 점검 기록이 없습니다.")
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("status") in ("pending", "not_checked"):
                messagebox.showinfo("용어 점검", "아직 용어 점검이 완료되지 않았습니다.\n" + data.get("error", "번역 작업 진행 중"))
                return
            window = ctk.CTkToplevel(self)
            window.title("번역 용어 점검")
            window.geometry("850x500")
            text = ctk.CTkTextbox(window)
            text.pack(fill="both", expand=True, padx=12, pady=12)
            warnings = data.get("warnings", [])
            text.insert("1.0", "표기 일치 기준의 참고 점검입니다. 문맥과 활용형은 직접 확인해 주세요.\n\n" +
                ("\n\n".join(f"{w['page']}페이지 / {w['element_id']}\n{w['source']} → {w['target']}\n{w['reason']}"
                    + (f"\n원문: {w['source_text']}\n번역문: {w['translated_text']}" if 'source_text' in w else '')
                    for w in warnings) or "지정 번역어 누락 후보 없음"))
            text.configure(state="disabled")
        except (OSError, ValueError, KeyError) as exc:
            show_error("용어 점검 기록 오류", str(exc))

    def _open_review_file(self, kind):
        if kind == "source":
            path = self.input_path
        elif kind == "result":
            path = self.result_path
        else:
            path = os.path.join(self.target_output_dir, f"{self.current_base_name}_translated.review.json")
        if not path or not os.path.isfile(path):
            messagebox.showinfo("안내", "아직 확인할 파일이 없습니다.")
            return
        if kind == "report":
            with open(path, encoding="utf-8") as stream:
                report = json.load(stream)
            issues = report.get("issues", [])
            details = "\n".join(f"{i.get('page') or '-'}페이지 {i.get('element_id', '')}: {i['reason']}" for i in issues)
            messagebox.showinfo("검토 기록", f"상태: {report.get('status')}\n{report.get('error', '')}\n{details or '기록된 배치 문제 없음'}")
        else:
            os.startfile(os.path.abspath(path))

    def _download_result(self):
        if hasattr(self, 'result_path') and self.result_path:
            save_path = filedialog.asksaveasfilename(
                defaultextension=os.path.splitext(self.result_path)[1],
                initialfile=os.path.basename(self.result_path)
            )
            if save_path:
                shutil.copy2(self.result_path, save_path)
                messagebox.showinfo("Success", "파일이 저장되었습니다.")
        else:
            show_error("Error", "다운로드할 파일이 없습니다.")

    def _run_manual_export(self):
        if self.input_path and self.input_path.lower().endswith('.xlsx'):
            self._download_result()
            return
        if not self.current_base_name:
            show_error('Error', '작업 중인 파일 정보가 없습니다.')
            return

        # Ask for export type
        choice = messagebox.askquestion('Export Type', 'DOCX 또는 PDF로 내보내시겠습니까?\n(No: MD/TXT, Yes: DOCX/PDF)')

        if self.use_local_mode:
            target_dir = self.target_output_dir
        else:
            target_dir = os.path.join(OUTPUT_BASE, 'translated', self.current_base_name)

        merged_md = os.path.join(target_dir, f"{self.current_base_name}_translated.md")

        if choice == 'no':
            # MD and TXT export
            chunks_dir = os.path.join(target_dir, 'chunks')
            if not os.path.exists(chunks_dir):
                show_error('Error', f'청크 폴더를 찾을 수 없습니다: {chunks_dir}')
                return

            save_path = filedialog.asksaveasfilename(
                defaultextension='.md',
                initialfile=f'{self.current_base_name}_translated.md'
            )
            if save_path:
                try:
                    base_path = os.path.splitext(save_path)[0]
                    success = self.engine.export_all_chunks(chunks_dir, base_path)
                    if success:
                        messagebox.showinfo('Success', f'파일이 성공적으로 내보내졌습니다.\n({os.path.basename(base_path)}.md, {os.path.basename(base_path)}.txt)')
                    else:
                        show_error('Error', '내보내기 중 오류가 발생했습니다.')
                except (FileNotFoundError, PermissionError) as e:
                    show_error('Error', f'파일 접근 오류: {e}')
                except Exception as e:
                    import traceback
                    show_error('Error', f'내보내기 중 예기치 않은 오류 발생: {e}\n{traceback.format_exc()}')
        else:
            # DOCX or PDF export
            format_choice = messagebox.askquestion('Format Selection', 'PDF로 내보내시겠습니까?\n(No: DOCX, Yes: PDF)')

            if not os.path.exists(merged_md):
                show_error('Error', '병합된 Markdown 파일을 찾을 수 없습니다.')
                return

            if format_choice == 'yes':
                save_path = filedialog.asksaveasfilename(
                    defaultextension='.pdf',
                    initialfile=f'{self.current_base_name}_번역본.pdf'
                )
                ext = '.pdf'
            else:
                save_path = filedialog.asksaveasfilename(
                    defaultextension='.docx',
                    initialfile=f'{self.current_base_name}_translated.docx'
                )
                ext = '.docx'

            if save_path:
                try:
                    if ext == '.pdf':
                        if self.input_path.lower().endswith(".pdf"):
                            pdf_path = os.path.join(target_dir, f"{self.current_base_name}_번역본.pdf")
                            report_path = os.path.join(target_dir, f"{self.current_base_name}_translated.review.json")
                            with open(report_path, encoding="utf-8") as stream:
                                report = json.load(stream)
                            if report.get("status") != "completed" or not os.path.isfile(pdf_path):
                                raise ValueError("검증을 통과한 PDF가 없습니다. 검토 기록을 확인하세요.")
                            if os.path.abspath(pdf_path) != os.path.abspath(save_path):
                                shutil.copy2(pdf_path, save_path)
                            success = True
                        else:
                            exporter = PdfExporter()
                            success = exporter.export_from_markdown(merged_md, save_path, base_dir=target_dir)
                    else:
                        exporter = DocxExporter()
                        exporter.export_from_markdown(merged_md, save_path, base_dir=target_dir)
                        success = True

                    if success:
                        messagebox.showinfo('Success', f'파일이 성공적으로 내보내졌습니다: {os.path.basename(save_path)}')
                    else:
                        show_error('Error', '내보내기 중 오류가 발생했습니다.')
                except (FileNotFoundError, PermissionError) as e:
                    show_error('Error', f'파일 접근 오류: {e}')
                except Exception as e:
                    import traceback
                    show_error('Error', f'내보내기 중 예기치 않은 오류 발생: {e}\n{traceback.format_exc()}')

if __name__ == "__main__":
    app = TRPGTransApp()
    app.mainloop()
