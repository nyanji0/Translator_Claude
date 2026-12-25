"""Persistent defaults and display aliases; model calls always use real IDs."""
import json
import os
from pathlib import Path
import customtkinter as ctk
from tkinter import filedialog,messagebox,ttk
from tkinter import font as tkfont, TclError
from src.exporter import write_json_atomic

ROOT=Path(__file__).resolve().parent.parent
PATH=ROOT/'ui_settings.json'
DEFAULT_UI_FONT=ctk.ThemeManager.theme['CTkFont']['family']

def validate_settings(data):
    if not isinstance(data, dict):
        raise ValueError('설정 파일 형식이 올바르지 않습니다.')
    if not isinstance(data.get('ui_font_family',''),str):
        raise ValueError('화면 글꼴 이름은 문자열이어야 합니다.')
    if not isinstance(data.get('auto_model_roles',True),bool):
        raise ValueError('보조 모델 자동 배정 설정은 참/거짓이어야 합니다.')
    if data.get('source_language','ja') not in ('auto','ja','en','ko') or data.get('target_language','ko') not in ('ko','en','ja'):
        raise ValueError('입력·출력 언어 설정이 올바르지 않습니다.')
    for key in ('model_aliases', 'default_models'):
        value = data.get(key, {})
        if not isinstance(value, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k,v in value.items()):
            raise ValueError(f'설정 {key}는 문자열 이름과 값의 목록이어야 합니다.')
    hidden = data.get('hidden_models', [])
    if not isinstance(hidden, list) or any(not isinstance(x, str) for x in hidden):
        raise ValueError('설정 hidden_models는 모델 이름 목록이어야 합니다.')
    if 'second_pass_apply' in data and not isinstance(data['second_pass_apply'], bool):
        raise ValueError('second_pass_apply는 참/거짓이어야 합니다.')
    for key in ('glossary_save_dir', 'default_rulebook', 'output_directory', 'second_pass_model'):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f'설정 {key}는 경로 문자열이어야 합니다.')
    if data.get('default_output_format', 'pdf') not in ('pdf', 'txt', 'docx'):
        raise ValueError('출력 형식은 pdf, txt, docx 중 하나여야 합니다.')
    if data.get('output_policy', '원본 옆 outputs') not in ('원본 옆 outputs', '지정 폴더', '매번 선택'):
        raise ValueError('지원하지 않는 출력 폴더 정책입니다.')
    return data


def horizontal_font_family(family):
    """Windows @ families are vertical-writing variants, unsuitable for UI."""
    return family.strip().lstrip('@')


def install_ui_font(root, family):
    """Apply to existing and future widgets, preserving sizes and emphasis."""
    if not hasattr(root,'_ui_default_font_family'):
        root._ui_default_font_family=(DEFAULT_UI_FONT if DEFAULT_UI_FONT in tkfont.families(root)
                                     else tkfont.nametofont('TkDefaultFont',root=root).actual('family'))
    family=horizontal_font_family(family) or root._ui_default_font_family
    if family not in tkfont.families(root):
        return False
    root._ui_font_family=family
    for name in tkfont.names(root):
        if name.startswith('Tk'):
            tkfont.nametofont(name,root=root).configure(family=family)
    ctk.ThemeManager.theme['CTkFont']['family']=family
    def apply_widget(widget):
        family=root._ui_font_family
        # Configure public CTk widgets, not their internal icon/canvas fonts.
        if not isinstance(widget,ctk.CTkBaseClass) or getattr(widget,'_font_preview',False):return
        try:
            font=widget.cget('font')
            if isinstance(font,ctk.CTkFont):
                if font.cget('family')!=family:font.configure(family=family)
            elif isinstance(font,tuple) and font and font[0]!=family:
                widget.configure(font=(family,*font[1:]))
        except (ValueError,TclError,AttributeError):
            pass  # Frames and progress bars have no text font.
    if not getattr(root,'_ui_font_binding',None):
        root._ui_font_binding=root.bind_all('<Map>',lambda event:apply_widget(event.widget),add='+')
    def visit(widget):
        apply_widget(widget)
        for child in widget.winfo_children():visit(child)
    visit(root)
    return True


def load():
    if not PATH.exists():return {}
    try:
        return validate_settings(json.loads(PATH.read_text(encoding='utf-8')))
    except (ValueError, TypeError) as exc:
        raise ValueError(f'설정 파일을 확인해 주세요. 원본 파일은 보존했습니다: {PATH} / {exc}') from exc

class ModelCombo(ctk.CTkComboBox):
    def __init__(self,master,values,**kwargs):
        self.real_models=list(values);self.names={}
        super().__init__(master,values=values,**kwargs)
    def apply_settings(self,settings,default=None):
        validate_settings(settings)
        aliases=settings.get('model_aliases',{})
        hidden=settings.get('hidden_models',[])
        models=[m for m in self.real_models if m not in hidden]
        if not models:models=self.real_models[:1]
        names={}
        for m in models:
            label=aliases.get(m,'').strip() or m
            if label in names or label in self.real_models and label!=m:label=f'{label} [{m}]'
            names[label]=m
        self.names=names
        self.configure(values=list(names) or ['설치된 모델 없음'])
        self.set(default if default in models else (models[0] if models else ''))
    def get(self):
        text=super().get()
        return self.names.get(text,text)
    def set(self,value):
        super().set(next((k for k,v in self.names.items() if v==value),value))

class FontCombo(ttk.Combobox):
    """Bounded font list with wheel scrolling instead of a native Menu."""
    def __init__(self,master,values,command):
        super().__init__(master,values=values,state='readonly',height=14,
                         postcommand=self._prepare_wheel)
        self.bind('<<ComboboxSelected>>',lambda _:command(self.get()))

    def _prepare_wheel(self):
        popup=self.tk.call('ttk::combobox::PopdownWindow',self._w)
        listbox=str(popup)+'.f.l'
        # Consume the event so the settings page underneath does not scroll.
        self.tk.call('bind',listbox,'<MouseWheel>',
            f'{listbox} yview scroll [expr {{%D > 0 ? -3 : (%D < 0 ? 3 : 0)}}] units; break')
        for event,step in (('<Button-4>',-3),('<Button-5>',3)):
            self.tk.call('bind',listbox,event,f'{listbox} yview scroll {step} units; break')


class SettingsWindow(ctk.CTkToplevel):
    def __init__(self,app,fetch):
        super().__init__(app);self.title('설정');self.geometry('850x750');self.app=app
        self.fetch=fetch;self.data=load();self.rows={}
        self.grid_columnconfigure(0,weight=1);self.grid_rowconfigure(1,weight=1)
        ctk.CTkLabel(self,text='기본값은 저장 후 다음 작업부터 적용됩니다. 진행 중인 작업은 변경하지 않습니다.').grid(row=0,column=0,pady=10)
        body=ctk.CTkScrollableFrame(self);body.grid(row=1,column=0,sticky='nsew',padx=12)
        ctk.CTkLabel(body,text='프로그램 화면 글꼴 · 저장 즉시 적용 (PDF 글꼴과 별개)').pack(anchor='w')
        self.font_families=sorted({f for f in tkfont.families(self) if not f.startswith('@')},key=str.casefold)
        self.font_family=FontCombo(body,values=['기본 글꼴',*self.font_families],command=self.preview_font)
        self.font_family.set(horizontal_font_family(self.data.get('ui_font_family','')) or '기본 글꼴');self.font_family.pack(fill='x')
        self.font_preview=ctk.CTkLabel(body,text='글꼴 미리보기 · 번역 검토 123 / 日本語 / English')
        self.font_preview._font_preview=True
        self.font_preview.pack(pady=8)
        self.preview_font(self.font_family.get())
        self.auto_roles=ctk.CTkCheckBox(body,text='보조 모델 자동 배정 (권장) · 용어집/검수/이미지 분석')
        self.auto_roles.pack(anchor='w',pady=8)
        if self.data.get('auto_model_roles',True):self.auto_roles.select()
        ctk.CTkLabel(body,text='아래 모델별 기본값은 고급 설정입니다. 자동 배정은 부적합한 보조 모델을 설치된 모델로 대체합니다.').pack(anchor='w')
        self.model_area=ctk.CTkFrame(body);self.model_area.pack(fill='x')
        self.defaults={}
        for role,title in [('translation','본문 번역'),('glossary','용어집 추출'),('review','2차 검수')]:
            ctk.CTkLabel(body,text=title+' 기본 모델 (실제 이름)').pack(anchor='w')
            combo=ctk.CTkComboBox(body,width=760,state='readonly');combo.pack(fill='x');self.defaults[role]=combo
        self.status=ctk.CTkLabel(body,text='');self.status.pack()
        ctk.CTkButton(body,text='모델 목록 새로고침 · 연결 확인',command=self.refresh_models).pack(pady=5)
        self.models=list(app.model_combo.real_models);self.render_models()
        ctk.CTkLabel(body,text='기본 공통 용어집 (비우면 선택 안 함)').pack(anchor='w')
        self.rulebook=ctk.CTkEntry(body);self.rulebook.pack(fill='x');self.rulebook.insert(0,self.data.get('default_rulebook',''))
        def choose():
            from src.file_dialogs import ask_open_file
            path=ask_open_file(parent=self,title='기본 공통 용어집 선택',filetypes=[('JSON','*.json')])
            if path:self.rulebook.delete(0,'end');self.rulebook.insert(0,path)
        ctk.CTkButton(body,text='공통 용어집 선택',command=choose).pack(pady=3)
        ctk.CTkButton(body,text='공통 용어집 파일 열기',command=self.open_glossary).pack(pady=3)
        ctk.CTkButton(body,text='공통 용어집 폴더 열기',command=lambda:self.open_folder(ROOT/'glossary')).pack(pady=3)
        ctk.CTkLabel(body,text='검토 완료 후 기본 출력 형식').pack(anchor='w')
        self.format=ctk.CTkOptionMenu(body,values=['pdf','docx','txt']);self.format.set(self.data.get('default_output_format','pdf'));self.format.pack()
        ctk.CTkLabel(body,text='저장 위치 기본값 (실제 저장 전 위치 선택 가능)').pack(anchor='w')
        self.policy=ctk.CTkOptionMenu(body,values=['원본 옆 outputs','매번 선택','지정 폴더']);self.policy.set(self.data.get('output_policy','원본 옆 outputs'));self.policy.pack()
        self.folder=ctk.CTkEntry(body);self.folder.pack(fill='x');self.folder.insert(0,self.data.get('output_directory',''))
        def folder():
            path=filedialog.askdirectory(parent=self)
            if path:self.folder.delete(0,'end');self.folder.insert(0,path)
        ctk.CTkButton(body,text='기본 출력 폴더 선택',command=folder).pack(pady=3)
        ctk.CTkButton(body,text='로그 폴더 열기',command=lambda:self.open_folder(ROOT/'Trans_Logs')).pack(pady=8)
        self.image_overlay=ctk.CTkCheckBox(body,text='문서 전체 이미지 글자 분석 · 글자 영역에 흰색 상자로 번역 표시')
        self.image_overlay.pack(anchor='w',pady=8)
        if self.data.get('image_overlay_enabled',True):self.image_overlay.select()
        ctk.CTkLabel(body,text='로컬 이미지 분석 모델 (본문 번역 모델과 별도)').pack(anchor='w')
        self.image_model=ctk.CTkComboBox(body,values=self.models or ['qwen3-vl:8b'])
        self.image_model.set(self.data.get('image_analysis_model','qwen3-vl:8b'));self.image_model.pack(fill='x')
        ctk.CTkButton(self,text='설정 저장',command=self.save).grid(row=2,column=0,pady=12)
    def preview_font(self,value):
        value=horizontal_font_family(value)
        family=value if value in self.font_families else ctk.ThemeManager.theme['CTkFont']['family']
        self.font_preview.configure(font=(family,16))
    def open_folder(self,path):
        path.mkdir(parents=True,exist_ok=True);os.startfile(str(path))
    def open_glossary(self):
        try:
            from src.glossary_editor import GlossaryEditor
            path=self.rulebook.get().strip()
            if not path:raise ValueError('열 공통 용어집을 먼저 선택하세요.')
            GlossaryEditor(self,path)
        except Exception as exc:messagebox.showerror('용어집 열기',str(exc),parent=self)
    def render_models(self):
        for w in self.model_area.winfo_children():w.destroy()
        self.rows={}
        ctk.CTkLabel(self.model_area,text='모델 실제 이름 / 별명 / 목록 표시').pack(anchor='w')
        for model in self.models:
            row=ctk.CTkFrame(self.model_area);row.pack(fill='x',pady=3)
            ctk.CTkLabel(row,text=model,wraplength=400,width=400,anchor='w').pack(side='left')
            alias=ctk.CTkEntry(row,width=220);alias.pack(side='left');alias.insert(0,self.data.get('model_aliases',{}).get(model,''))
            visible=ctk.CTkCheckBox(row,text='표시',width=70);visible.pack(side='left')
            if model not in self.data.get('hidden_models',[]):visible.select()
            self.rows[model]=(alias,visible)
        for role,combo in self.defaults.items():
            combo.configure(values=self.models or ['설치된 모델 없음'])
            value=self.data.get('default_models',{}).get(role,'')
            combo.set(value if value in self.models else (self.models[0] if self.models else ''))
    def refresh_models(self):
        self.data['model_aliases']={m:a.get() for m,(a,v) in self.rows.items()}
        self.data['hidden_models']=[m for m,(a,v) in self.rows.items() if not v.get()]
        self.data['default_models']={r:c.get() for r,c in self.defaults.items()}
        self.models=self.fetch();self.render_models();self.status.configure(text=f'설치 모델 {len(self.models)}개 확인' if self.models else 'Ollama 연결 또는 설치 모델을 확인하세요.')
    def save(self):
        try:
            aliases={m:a.get().strip() for m,(a,v) in self.rows.items()}
            hidden=[m for m,(a,v) in self.rows.items() if not v.get()]
            defaults={r:c.get() for r,c in self.defaults.items()}
            if self.models and any(m not in self.models or m in hidden for m in defaults.values()):raise ValueError('기본 모델은 설치되어 있고 목록 표시가 켜져 있어야 합니다.')
            rule=self.rulebook.get().strip()
            if rule:
                from src.glossary.loader import GlossaryLoader
                GlossaryLoader().load(rule)
            folder=self.folder.get().strip()
            if self.policy.get()=='지정 폴더' and (not folder or not Path(folder).is_dir()):raise ValueError('존재하는 출력 폴더를 선택하세요.')
            data=load();data.update(model_aliases=aliases,hidden_models=hidden,default_models=defaults,default_rulebook=rule,default_output_format=self.format.get(),output_policy=self.policy.get(),output_directory=folder)
            family=horizontal_font_family(self.font_family.get())
            if family!='기본 글꼴' and family not in self.font_families:raise ValueError('설치된 화면 글꼴을 선택하세요.')
            data['ui_font_family']='' if family=='기본 글꼴' else family
            data['auto_model_roles']=bool(self.auto_roles.get())
            data.update(image_overlay_enabled=bool(self.image_overlay.get()),image_analysis_model=self.image_model.get().strip())
            if not data['auto_model_roles'] and data['image_overlay_enabled'] and data['image_analysis_model'] not in self.models:raise ValueError('설치된 이미지 분석 모델을 선택하세요.')
            validate_settings(data)
            write_json_atomic(PATH,data)
            install_ui_font(self.app,data['ui_font_family'])
            if not self.app.is_running:self.app._apply_app_settings(data,self.models)
            else:
                self.app.pending_settings=True
                self.app.pending_models=list(self.models)
            messagebox.showinfo('설정 저장','저장했습니다. 화면 글꼴은 즉시 적용되었습니다. 번역 관련 설정은 다음 작업부터 적용됩니다.',parent=self)
            self.destroy()
        except Exception as exc:messagebox.showerror('설정 저장 오류',str(exc),parent=self)
