"""Page-oriented translation editor; source PDF is read-only."""
import hashlib
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox
from src.error_dialog import show_error
import customtkinter as ctk
import fitz
from src.translation_review import save_edit


class TranslationPageEditor(ctk.CTkToplevel):
    def __init__(self, parent, path, snapshot, texts, issues, on_saved):
        source = Path(snapshot['source_file'])
        with source.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if snapshot.get('source_sha256') and digest != snapshot['source_sha256']:
            raise ValueError('원본 PDF가 변경됐습니다. 해당 번역 작업의 원본을 선택해 주세요.')
        doc = fitz.open(source)
        if doc.needs_pass:
            doc.close()
            raise ValueError('암호화된 PDF는 미리보기를 열 수 없습니다.')
        super().__init__(parent)
        self.doc = doc
        self.path, self.snapshot = Path(path), snapshot
        self.regions = {r['id']: r for r in snapshot['regions']}
        self.texts = {k: texts.get(k, r['translated']) for k, r in self.regions.items()}
        self.saved_texts = dict(self.texts)
        self.issues, self.on_saved = issues or [], on_saved
        self.current = None
        self.page_index, self.scale = 0, 1.25
        self.title('번역 검토용 편집 · 원본 페이지와 대조')
        self.geometry('1280x860')
        self.minsize(1000, 700)
        self.transient(parent)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(1, weight=1)
        bar = ctk.CTkFrame(self)
        bar.grid(row=0, column=0, columnspan=3, sticky='ew', padx=8, pady=6)
        ctk.CTkLabel(bar, text='원본 위치를 클릭해 번역문 수정 · 빨강: 검토 항목 · 파랑: 선택 영역').pack(side='left', padx=8)
        ctk.CTkButton(bar, text='축소', width=55, command=lambda: self.zoom(-.25)).pack(side='left', padx=3)
        ctk.CTkButton(bar, text='확대', width=55, command=lambda: self.zoom(.25)).pack(side='left', padx=3)
        ctk.CTkButton(bar, text='수정 저장', command=self.save).pack(side='right', padx=8)
        pages = ctk.CTkScrollableFrame(self, width=110)
        pages.grid(row=1, column=0, sticky='ns', padx=6)
        issue_pages = {i.get('page') for i in self.issues}
        for number in range(len(doc)):
            ctk.CTkButton(pages, width=90, text=f'{number+1}페이지'+(' !' if number+1 in issue_pages else ''),
                          command=lambda n=number:self.show_page(n)).pack(pady=3)
        view = ctk.CTkFrame(self)
        view.grid(row=1, column=1, sticky='nsew')
        view.grid_rowconfigure(0, weight=1); view.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(view, background='#444444', highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        sy = ttk.Scrollbar(view, orient='vertical', command=self.canvas.yview)
        sx = ttk.Scrollbar(view, orient='horizontal', command=self.canvas.xview)
        sy.grid(row=0, column=1, sticky='ns'); sx.grid(row=1, column=0, sticky='ew')
        self.canvas.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.canvas.bind('<Button-1>', self.click)
        self.canvas.bind('<MouseWheel>', lambda e:self.canvas.yview_scroll(-int(e.delta/120), 'units'))
        side = ctk.CTkFrame(self)
        side.grid(row=1, column=2, sticky='nsew', padx=8)
        side.grid_columnconfigure(0, weight=1)
        side.grid_rowconfigure(4, weight=1)
        self.location = ctk.CTkLabel(side, text='페이지 / 영역을 선택하세요')
        self.location.grid(row=0, column=0, sticky='ew')
        self.rows = ttk.Treeview(side, columns=('text',), show='headings', height=5)
        self.rows.heading('text', text='현재 페이지 문단 (그림 뒤 영역도 선택 가능)')
        self.rows.grid(row=1, column=0, sticky='ew')
        self.rows.bind('<<TreeviewSelect>>', self.pick_row)
        self.source_box = ctk.CTkTextbox(side, height=130, wrap='word')
        self.source_box.grid(row=2, column=0, sticky='ew', pady=5)
        ctk.CTkLabel(side, text='번역문 · 직접 수정 가능').grid(row=3, column=0)
        self.target_box = ctk.CTkTextbox(side, wrap='word')
        self.target_box.grid(row=4, column=0, sticky='nsew')
        self.details = ctk.CTkTextbox(side, height=150, wrap='word')
        self.details.grid(row=5, column=0, sticky='ew', pady=5)
        self.status = ctk.CTkLabel(self, text='원본 PDF 위치 참고 화면입니다. 수정 저장 후 기존 검토 창에서 배치 검사·최종 PDF 생성을 진행하세요.', wraplength=1100)
        self.status.grid(row=2, column=0, columnspan=3, sticky='ew', pady=6)
        first = next((r for r in self.regions.values() if any(self.matches(i, r) for i in self.issues)), None)
        self.show_page((first['page']-1) if first else 0)
        if first:self.select(first['id'])
        self.after(100, self.grab_set)

    @staticmethod
    def matches(issue, region):
        key = issue.get('element_id', '')
        return key == region['id'] or key.startswith(region['id']+'_cell_') or (not key and issue.get('page') == region['page'])

    def stash(self):
        if self.current:
            self.texts[self.current] = self.target_box.get('1.0', 'end-1c')

    def show_page(self, index):
        self.stash()
        self.page_index = index
        self.current = None
        self.target_box.delete('1.0','end')
        self.source_box.configure(state='normal'); self.source_box.delete('1.0','end'); self.source_box.configure(state='disabled')
        self.details.configure(state='normal'); self.details.delete('1.0','end'); self.details.configure(state='disabled')
        self.rows.delete(*self.rows.get_children())
        for key, r in self.regions.items():
            if r['page'] == index+1:
                self.rows.insert('', 'end', iid=key, values=(r['source'][:70],))
        self.render()
        first = next(iter(self.rows.get_children()), None)
        if first:self.select(first)
        else:self.location.configure(text=f'{index+1}페이지 · 번역 텍스트 영역 없음')

    def render(self):
        page = self.doc[self.page_index]
        pix = page.get_pixmap(matrix=fitz.Matrix(self.scale, self.scale), alpha=False, colorspace=fitz.csRGB)
        self.photo = tk.PhotoImage(master=self, data=pix.tobytes('png'))
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, image=self.photo, anchor='nw')
        self.canvas.configure(scrollregion=(0,0,pix.width,pix.height))
        self.boxes = []
        for key, r in self.regions.items():
            if r['page'] != self.page_index+1 or not r.get('bbox'):continue
            rect = fitz.Rect(r['bbox']) * page.rotation_matrix
            rect = rect * self.scale
            color = '#339cff' if key == self.current else '#e84d4d' if any(self.matches(i,r) for i in self.issues) else '#36a16b'
            self.canvas.create_rectangle(*rect, outline=color, width=3 if key == self.current else 1)
            self.boxes.append((key, rect))

    def click(self, event):
        point = fitz.Point(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        hits = [(key, rect) for key,rect in self.boxes if point in rect]
        if hits:self.select(min(hits, key=lambda item:item[1].get_area())[0])

    def pick_row(self, _event=None):
        selected = self.rows.selection()
        if selected and selected[0] != self.current:self.select(selected[0])

    def select(self, key):
        self.stash()
        self.current = key
        r = self.regions[key]
        self.location.configure(text=f"{r['page']}페이지 · {key}")
        self.source_box.configure(state='normal'); self.source_box.delete('1.0','end')
        self.source_box.insert('1.0', r['source']); self.source_box.configure(state='disabled')
        self.target_box.delete('1.0','end'); self.target_box.insert('1.0', self.texts[key])
        reasons = [i.get('reason','') for i in self.issues if self.matches(i,r)]
        details = '\n\n'.join(reasons or ['등록된 검토 항목 없음'])
        details += '\n\n1차 번역:\n'+r.get('draft_translated',r['translated'])
        details += '\n\n2차 번역:\n'+r.get('reviewed_translated',r['translated'])
        self.details.configure(state='normal'); self.details.delete('1.0','end')
        self.details.insert('1.0', details); self.details.configure(state='disabled')
        self.rows.selection_set(key); self.rows.see(key)
        self.render()
        # Bring the selected paragraph into view, even near the bottom of a page.
        rect = next((rect for item, rect in self.boxes if item == key), None)
        if rect is not None:
            bounds = self.canvas.bbox('all')
            if bounds:
                self.canvas.yview_moveto(max(0, (rect.y0 - 60) / max(1, bounds[3])))
                self.canvas.xview_moveto(max(0, (rect.x0 - 30) / max(1, bounds[2])))

    def zoom(self, step):
        self.scale = max(.5, min(2.5, self.scale+step))
        self.render()

    def save(self):
        self.stash()
        try:
            if any(not value.strip() for value in self.texts.values()):
                raise ValueError('빈 번역문은 저장할 수 없습니다.')
            for key, text in self.texts.items():
                if text != self.saved_texts[key]:
                    save_edit(self.path, self.snapshot, self.regions[key], text)
            self.on_saved(dict(self.texts))
            self.saved_texts = dict(self.texts)
            self.status.configure(text='수정 저장 완료. 기존 검토 창에도 반영했습니다. 창을 닫고 배치 검사·최종 생성을 진행하세요.')
            return True
        except (OSError, ValueError) as exc:
            show_error('수정 저장 실패', str(exc), parent=self)
            return False

    def close(self):
        self.stash()
        if self.texts != self.saved_texts:
            answer = messagebox.askyesnocancel('수정 내용 저장', '수정 내용을 저장하고 닫을까요?', parent=self)
            if answer is None or (answer and not self.save()):return
        self.destroy()

    def destroy(self):
        if not self.doc.is_closed:self.doc.close()
        super().destroy()
