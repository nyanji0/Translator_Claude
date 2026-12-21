"""Page preview and direct editing controls for completed PDFs."""
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from src.error_dialog import show_error
from pathlib import Path
import customtkinter as ctk
import fitz

from src.pdf_editor import PdfEditorDocument
from src.file_dialogs import ask_open_file


class PdfEditorWindow(ctk.CTkToplevel):
    def __init__(self, parent, path):
        model = PdfEditorDocument(path)
        super().__init__(parent)
        self.model = model
        self.page_number, self.zoom, self.selected = 0, 1.25, None
        self.title('PDF 편집 · ' + Path(path).name)
        self.geometry('1200x850')
        self.protocol('WM_DELETE_WINDOW', self.close)
        toolbar = ctk.CTkFrame(self); toolbar.pack(fill='x', padx=8, pady=8)
        for title, command in [('이전 페이지', lambda: self.navigate(-1)), ('다음 페이지', lambda: self.navigate(1)),
                               ('축소', lambda: self.resize(-.25)), ('확대', lambda: self.resize(.25)),
                               ('실행 취소', lambda: self.history(False)), ('다시 실행', lambda: self.history(True)),
                               ('다른 이름으로 저장', self.save)]:
            ctk.CTkButton(toolbar, text=title, width=120, command=command).pack(side='left', padx=3)
        pagebar = ctk.CTkFrame(self); pagebar.pack(fill='x')
        self.page_entry = ctk.CTkEntry(pagebar, width=65); self.page_entry.pack(side='left', padx=8)
        self.page_entry.bind('<Return>', self.jump_page)
        ctk.CTkLabel(pagebar, text=f'/ {len(self.model.doc)} 페이지').pack(side='left')
        ctk.CTkButton(pagebar, text='이동', width=60, command=self.jump_page).pack(side='left')
        ctk.CTkButton(pagebar, text='찾기·일괄 수정 (Ctrl+F)', command=self.find_dialog).pack(side='right', padx=8)
        self.edge_arm = None
        self.toast_job = None
        self.status = ctk.CTkLabel(self, text=''); self.status.pack(fill='x')
        body = ctk.CTkFrame(self); body.pack(fill='both', expand=True, padx=8, pady=8)
        preview = tk.Frame(body); preview.pack(side='left', fill='both', expand=True)
        self.canvas = tk.Canvas(preview, bg='#555555', highlightthickness=0)
        horizontal = tk.Scrollbar(preview, orient='horizontal', command=self.canvas.xview)
        vertical = tk.Scrollbar(preview, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        preview.rowconfigure(0, weight=1); preview.columnconfigure(0, weight=1)
        self.canvas.grid(row=0,column=0,sticky='nsew'); vertical.grid(row=0,column=1,sticky='ns')
        horizontal.grid(row=1,column=0,sticky='ew')
        panel = ctk.CTkFrame(body, width=280); panel.pack(side='right',fill='y',padx=8)
        self.mode = ctk.CTkOptionMenu(panel, values=['문단 편집', '개별 영역 편집', '이미지 선택'])
        self.mode.pack(fill='x', padx=8, pady=8)
        ctk.CTkLabel(panel, text='클릭: 기존 항목 선택\n드래그: 새 항목 영역 지정\n위치 단위: PDF pt', justify='left').pack(padx=8)
        self.fields = {}
        for key, label, initial in [('x','왼쪽',0),('y','위쪽',0),('w','폭',150),('h','높이',50),('size','글자 크기',12)]:
            row=ctk.CTkFrame(panel);row.pack(fill='x',padx=8,pady=2)
            ctk.CTkLabel(row,text=label,width=80).pack(side='left')
            entry=ctk.CTkEntry(row,width=140);entry.pack(side='left');entry.insert(0,str(initial));self.fields[key]=entry
        self.text = ctk.CTkTextbox(panel, width=270, height=230);self.text.pack(fill='both',expand=True,padx=8,pady=8)
        for label,command in [('텍스트 적용',self.apply_text),('이미지 교체 / 추가',self.apply_image),('선택 항목 삭제',self.delete)]:
            ctk.CTkButton(panel,text=label,command=command).pack(fill='x',padx=8,pady=4)
        ctk.CTkLabel(panel,text='수정 텍스트는 한국어 기본 글꼴로 적용됩니다.\n이미지 교체는 기존 위치·회전을 유지합니다.\n다른 비율의 이미지는 늘어나 보일 수 있습니다.',wraplength=270).pack(padx=8,pady=8)
        self.canvas.bind('<ButtonPress-1>',self.press)
        self.canvas.bind('<ButtonRelease-1>',self.release)
        self.canvas.bind('<B1-Motion>',self.drag)
        self.toast = tk.Label(preview, bg='#666666', fg='white', padx=14, pady=8)
        self.canvas.bind('<MouseWheel>', self.wheel)
        self.canvas.bind('<Button-4>', lambda e: self.wheel(e, -1))
        self.canvas.bind('<Button-5>', lambda e: self.wheel(e, 1))
        self.bind('<Control-f>', self.find_dialog)
        self.bind('<Control-F>', self.find_dialog)
        self.render()

    def guard(self, action):
        if getattr(self, 'bulk_busy', False):return
        try: action()
        except Exception as exc: show_error('PDF 편집 오류',str(exc),parent=self)

    def clear(self):
        self.selected=None;self.canvas.delete('selection');self.text.delete('1.0','end')
        self.remember_draft()

    def remember_draft(self):
        self.draft_baseline=(self.text.get('1.0','end-1c'),tuple(e.get() for e in self.fields.values()))

    def has_draft(self):
        return self.draft_baseline != (self.text.get('1.0','end-1c'),tuple(e.get() for e in self.fields.values()))

    def discard_draft(self):
        if getattr(self, 'bulk_busy', False):return False
        return not self.has_draft() or messagebox.askyesno('미적용 입력',
            '아직 적용하지 않은 입력을 버릴까요? 유지하려면 취소 후 적용 버튼을 눌러 주세요.',parent=self)

    def render(self, clear=True):
        self.hide_toast()
        if clear:self.clear()
        pix=self.model.doc[self.page_number].get_pixmap(matrix=fitz.Matrix(self.zoom,self.zoom),alpha=False)
        self.photo=tk.PhotoImage(data=pix.tobytes('ppm'))
        self.canvas.delete('all');self.canvas.create_image(0,0,image=self.photo,anchor='nw')
        self.canvas.configure(scrollregion=(0,0,pix.width,pix.height))
        if not clear and self.selected:self.mark(fitz.Rect(self.selected['bbox']))
        self.page_entry.delete(0, 'end'); self.page_entry.insert(0, str(self.page_number+1))
        self.status.configure(text=f'{self.page_number+1} / {len(self.model.doc)}페이지 · {self.zoom:.0%}'+(' · 저장하지 않은 변경 있음' if self.model.dirty else ''))

    def navigate(self, offset):
        if not self.discard_draft():return
        self.page_number=max(0,min(len(self.model.doc)-1,self.page_number+offset));self.render()
        self.canvas.yview_moveto(1 if offset < 0 else 0)
        self.edge_arm = None

    def jump_page(self, event=None):
        try:
            number = int(self.page_entry.get())
            if not 1 <= number <= len(self.model.doc):
                raise ValueError()
        except ValueError:
            show_error('페이지 이동 오류', f'1~{len(self.model.doc)} 사이의 정수를 입력해 주세요.', parent=self)
            self.page_entry.delete(0,'end'); self.page_entry.insert(0,str(self.page_number+1))
            return 'break'
        if self.discard_draft():
            self.page_number = number-1; self.render(); self.canvas.yview_moveto(0)
            self.edge_arm = None
        else:
            self.page_entry.delete(0,'end'); self.page_entry.insert(0,str(self.page_number+1))
        return 'break'

    def show_toast(self, text):
        if self.toast_job:
            self.after_cancel(self.toast_job)
        self.toast.configure(text=text)
        self.toast.place(relx=.5, rely=.9, anchor='center')
        self.toast_job = self.after(2000, self.hide_toast)

    def hide_toast(self):
        if self.toast_job:
            self.after_cancel(self.toast_job)
        self.toast.place_forget(); self.toast_job = None; self.edge_arm = None

    def wheel(self, event, direction=None):
        if getattr(self, 'bulk_busy', False):return 'break'
        if direction is None:
            if not event.delta:return 'break'
            direction = -1 if event.delta > 0 else 1
        top, bottom = self.canvas.yview()
        at_edge = top <= .001 if direction < 0 else bottom >= .999
        if not at_edge:
            self.edge_arm = None
            self.canvas.yview_scroll(direction * 3, 'units')
            return 'break'
        if (direction < 0 and self.page_number == 0) or (direction > 0 and self.page_number == len(self.model.doc)-1):
            self.edge_arm = None
            self.show_toast('첫 번째 페이지입니다' if direction < 0 else '마지막 페이지입니다')
        elif self.edge_arm and self.edge_arm[0] == direction and time.monotonic() < self.edge_arm[1]:
            self.hide_toast(); self.navigate(direction)
        else:
            self.show_toast('한 번 더 하면 이전 페이지로 넘어갑니다' if direction < 0 else '한 번 더 하면 다음 페이지로 넘어갑니다')
            self.edge_arm = (direction, time.monotonic()+2)
        return 'break'

    def find_dialog(self, event=None):
        if getattr(self, 'bulk_busy', False):return 'break'
        if getattr(self, 'search_window', None) and self.search_window.winfo_exists():
            self.search_window.lift(); return 'break'
        win = ctk.CTkToplevel(self); self.search_window = win
        win.title('PDF 글자 찾기·일괄 수정'); win.geometry('480x270')
        ctk.CTkLabel(win,text='PDF 텍스트 전체 검색 (이미지 속 글자 제외)').pack(pady=8)
        query=ctk.CTkEntry(win,placeholder_text='찾을 글자',width=420); query.pack(pady=4)
        replacement=ctk.CTkEntry(win,placeholder_text='바꿀 글자 (비우면 삭제)',width=420);replacement.pack(pady=4)
        status=ctk.CTkLabel(win,text='');status.pack()
        state={'query':None,'index':-1}
        def find():
            def action():
                hits=self.model.find_matches(query.get())
                if not hits:status.configure(text='검색 결과가 없습니다.');return
                if not self.discard_draft():return
                state['index'] = (state['index']+1)%len(hits) if state['query']==query.get() else 0
                state['query']=query.get()
                number,item=hits[state['index']];self.page_number=number;self.render();self.mark(fitz.Rect(item['match_bbox']))
                box=fitz.Rect(item['match_bbox'])*self.model.doc[number].rotation_matrix
                self.canvas.yview_moveto(max(0,box.y0/self.model.doc[number].rect.height-.1))
                status.configure(text=f"{state['index']+1}/{len(hits)}개 일치 · {number+1}페이지")
            self.guard(action)
        def replace():
            def action():
                hits=self.model.find_matches(query.get()); count=len(hits)
                if not count:status.configure(text='검색 결과가 없습니다.');return
                if not self.discard_draft():return
                if not messagebox.askyesno('일괄 수정',f'{count}곳을 수정할까요? 영역 크기와 기본 글꼴 제한이 적용됩니다. 실패하면 전체 취소됩니다.',parent=win):return
                self.start_bulk_replace(query.get(),replacement.get(),win,status,state)
            self.guard(action)
        ctk.CTkButton(win,text='다음 찾기',command=find).pack(pady=3)
        ctk.CTkButton(win,text='전체 일괄 수정',command=replace).pack(pady=3)
        query.bind('<Return>',lambda e:find());query.focus_set()
        return 'break'

    def start_bulk_replace(self, query, replacement, owner, status, state):
        dialog=ctk.CTkToplevel(self);dialog.title('일괄 수정 진행');dialog.geometry('380x140')
        label=ctk.CTkLabel(dialog,text='수정 준비 중…');label.pack(pady=12)
        cancelled=threading.Event();events=queue.Queue()
        ctk.CTkButton(dialog,text='취소 (전체 변경 취소)',command=cancelled.set).pack()
        dialog.protocol('WM_DELETE_WINDOW',cancelled.set)
        dialog.grab_set();self.bulk_busy=True
        def work():
            try:
                count=self.model.replace_all(query,replacement,
                    progress=lambda n,total:events.put(('progress',n,total)),cancel=cancelled.is_set)
                events.put(('done',count))
            except Exception as exc:events.put(('error',str(exc)))
        def poll():
            try:
                while True:
                    event=events.get_nowait()
                    if event[0]=='progress':label.configure(text=f'{event[1]}/{event[2]}개 영역 처리')
                    else:
                        self.bulk_busy=False;dialog.grab_release();dialog.destroy()
                        if event[0]=='done':
                            self.render();status.configure(text=f'{event[1]}곳 수정 완료 · PDF 저장 필요');state['query']=None
                        else:show_error('일괄 수정 취소',event[1],parent=owner)
                        return
            except queue.Empty:pass
            self.after(80,poll)
        threading.Thread(target=work,daemon=True).start();self.after(80,poll)

    def resize(self, delta):
        if getattr(self, 'bulk_busy', False):return
        self.zoom=max(.5,min(3,self.zoom+delta));self.render(clear=False)

    def history(self, redo):
        if not self.discard_draft():return
        self.guard(lambda: self.model.undo(redo));self.render()

    def point(self,event):
        return fitz.Point(self.canvas.canvasx(event.x)/self.zoom,self.canvas.canvasy(event.y)/self.zoom) * self.model.doc[self.page_number].derotation_matrix

    def press(self,event):
        if getattr(self, 'bulk_busy', False):return 'break'
        self.start=self.point(event)

    def drag(self,event):
        if getattr(self, 'bulk_busy', False):return 'break'
        self.mark(fitz.Rect(self.start,self.point(event)).normalize())

    def mark(self,rect):
        box=rect*self.model.doc[self.page_number].rotation_matrix
        self.canvas.delete('selection')
        self.canvas.create_rectangle(*(v*self.zoom for v in box),outline='#ff5b35',width=2,tags='selection')

    def release(self,event):
        self.guard(lambda:self.choose(event))

    def choose(self,event):
        if not self.discard_draft():return
        end=self.point(event)
        self.clear()
        if abs(end-self.start)<3:
            kind='image' if self.mode.get()=='이미지 선택' else 'text'
            hits=[item for item in self.model.items(self.page_number,kind) if fitz.Rect(item['bbox']).contains(end)]
            if not hits:return
            self.selected=min(hits,key=lambda item:fitz.Rect(item['bbox']).get_area())
            if kind=='text' and self.mode.get()=='문단 편집':
                self.selected=self.model.paragraph(self.page_number,self.selected)
            rect=fitz.Rect(self.selected['bbox'])
            if kind=='text':
                self.text.insert('1.0',self.selected['text']);self.value('size',self.selected['size'])
        else:
            rect=fitz.Rect(self.start,end).normalize()
        for key,value in [('x',rect.x0),('y',rect.y0),('w',rect.width),('h',rect.height)]:self.value(key,value)
        self.mark(rect)
        self.remember_draft()

    def value(self,key,value):
        self.fields[key].delete(0,'end');self.fields[key].insert(0,f'{value:.3f}')

    def bounds(self):
        x,y,w,h=(float(self.fields[k].get()) for k in ('x','y','w','h'))
        return (x,y,x+w,y+h)

    def apply_text(self):
        def action():
            if self.selected and self.selected['kind']!='text':raise ValueError('텍스트를 선택하거나 새 영역을 드래그해 주세요.')
            text=self.text.get('1.0','end-1c')
            if not text.strip():raise ValueError('텍스트를 입력해 주세요. 삭제하려면 선택 항목 삭제를 사용하세요.')
            size=float(self.fields['size'].get())
            bounds=self.bounds()
            if self.selected and self.selected.get('paragraph'):
                bounds=self.model.paragraph_bounds(self.page_number,self.selected,text,size)
                rect=fitz.Rect(bounds)
                for key,value in [('x',rect.x0),('y',rect.y0),('w',rect.width),('h',rect.height)]:self.value(key,value)
                self.mark(rect)
                if not messagebox.askokcancel('문단 배치 확인', '표시된 영역에 줄바꿈을 다시 계산하여 적용합니다. 적용 후 실행 취소할 수 있습니다.', parent=self):return
            self.model.edit_text(self.page_number,self.selected,text,bounds,size);self.render()
        self.guard(action)

    def apply_image(self):
        def action():
            if self.selected and self.selected['kind']!='image':raise ValueError('이미지를 선택하거나 새 영역을 드래그해 주세요.')
            path=ask_open_file(parent=self,title='이미지 선택',filetypes=[('이미지','*.png *.jpg *.jpeg')])
            if path:self.model.edit_image(self.page_number,self.selected,path,self.bounds());self.render()
        self.guard(action)

    def delete(self):
        def action():
            if not self.selected:raise ValueError('삭제할 항목을 먼저 선택해 주세요.')
            if self.selected['kind']=='text':
                self.model.edit_text(self.page_number,self.selected,'',self.selected['bbox'],12)
            else:self.model.edit_image(self.page_number,self.selected)
            self.render()
        self.guard(action)

    def save(self):
        if getattr(self, 'bulk_busy', False):return 'break'
        if self.has_draft():
            messagebox.showwarning('미적용 입력','입력한 내용을 적용한 뒤 저장해 주세요.',parent=self)
            return
        path=filedialog.asksaveasfilename(parent=self,title='편집한 PDF 저장',defaultextension='.pdf',
            initialfile=self.model.source.stem+'_edited.pdf',filetypes=[('PDF','*.pdf')])
        if path:self.guard(lambda:self.model.save(path));self.render()

    def close(self):
        if getattr(self, 'bulk_busy', False):return
        self.hide_toast()
        if (self.model.dirty or self.has_draft()) and not messagebox.askyesno('PDF 편집 닫기','저장하지 않은 변경을 버리고 닫을까요?',parent=self):return
        self.model.close();self.destroy()
