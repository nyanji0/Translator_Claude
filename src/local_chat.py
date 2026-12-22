"""Embedded, streaming Ollama conversation panel."""
import json
import queue
import threading
import time
import requests
import customtkinter as ctk


def stream_chat(model, messages, emit, cancel, base_url='http://localhost:11434'):
    if cancel.is_set():
        raise RuntimeError('응답을 중지했습니다.')
    if sum(len(m['content']) for m in messages) > 24000:
        raise ValueError('대화가 길어졌습니다. 새 대화를 시작하거나 입력을 줄여 주세요.')
    payload = {'model': model, 'messages': messages, 'stream': True,
               'options': {'num_ctx': 16384, 'num_predict': 4096, 'temperature': 0.2}}
    if model.lower().startswith('qwen3:'):
        payload['think'] = False
    parts, started, size = [], time.monotonic(), 0
    with requests.post(base_url + '/api/chat', json=payload, stream=True, timeout=(10, 30)) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if cancel.is_set():
                raise RuntimeError('응답을 중지했습니다.')
            if time.monotonic() - started > 300:
                raise RuntimeError('응답 대기 시간이 5분을 초과했습니다.')
            if not line:
                continue
            item = json.loads(line)
            if item.get('error'):
                raise RuntimeError(item['error'])
            content = item.get('message', {}).get('content', '')
            size += len(content) + len(item.get('message', {}).get('thinking', ''))
            if size > 40000:
                raise RuntimeError('응답이 너무 길어 중단했습니다.')
            if content:
                parts.append(content)
                emit(content)
            if item.get('done'):
                if item.get('done_reason') == 'length':
                    raise RuntimeError('출력 한도로 응답이 잘렸습니다. 요청을 나눠 주세요.')
                if not ''.join(parts).strip():
                    raise RuntimeError('모델이 빈 응답을 반환했습니다.')
                return ''.join(parts)
    raise RuntimeError('응답 연결이 완료 전에 끊겼습니다.')


class LocalChatPanel(ctk.CTkFrame):
    def __init__(self, parent, model='qwen3:14b', context_provider=None):
        super().__init__(parent, width=420)
        self.host = parent
        self.visible = False
        self.closed = False
        self.poll_job = None
        self.expansion = None
        self.history, self.events = [], queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.context_provider = context_provider
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        header = ctk.CTkFrame(self)
        header.grid(row=0, column=0, sticky='ew', padx=10, pady=10)
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text='로컬 AI 대화').grid(row=0, column=0, sticky='w', padx=5)
        ctk.CTkButton(header, text='패널 접기', width=85, command=self.hide).grid(row=0, column=1, padx=5)
        self.model = ctk.CTkComboBox(header, values=[model])
        self.model.set(model)
        self.model.grid(row=1, column=0, sticky='ew', padx=5, pady=5)
        ctk.CTkButton(header, text='모델 새로고침', width=105, command=self.refresh_models).grid(row=1, column=1, padx=5)
        self.mode = ctk.CTkOptionMenu(header, values=['대화', '한국어 번역'])
        self.mode.grid(row=2, column=0, padx=5, pady=5, sticky='w')
        ctk.CTkButton(header, text='새 대화', width=105, command=self.clear).grid(row=2, column=1, padx=5)
        self.status = ctk.CTkLabel(self, wraplength=370, justify='left', text='로컬 Ollama 연결 · 문서와 용어집은 자동 변경하지 않습니다.')
        self.status.grid(row=1, column=0, padx=10, sticky='w')
        self.output = ctk.CTkTextbox(self, wrap='word', state='disabled')
        self.output.grid(row=2, column=0, sticky='nsew', padx=10, pady=5)
        self.input = ctk.CTkTextbox(self, height=120, wrap='word')
        self.input.grid(row=3, column=0, sticky='ew', padx=10, pady=5)
        self.input.bind('<Control-Return>', lambda _: self.send())
        bar = ctk.CTkFrame(self)
        bar.grid(row=4, column=0, sticky='ew', padx=10, pady=10)
        self.send_button = ctk.CTkButton(bar, text='보내기 (Ctrl+Enter)', command=self.send)
        self.send_button.pack(side='right', padx=5, pady=5)
        ctk.CTkButton(bar, text='중지', width=65, command=self.stop).pack(side='right', padx=5)
        ctk.CTkButton(bar, text='답변 복사', width=85, command=self.copy).pack(side='left', padx=5)
        if context_provider:
            ctk.CTkButton(self, text='선택한 용어를 입력에 넣기', command=self.insert_context).grid(row=5, column=0, pady=5)
        self.poll_job = self.after(100, self.poll)
        self.refresh_models()

    def activate(self):
        if not self.visible:
            self.host.update_idletasks()
            width, height = self.host.winfo_width(), self.host.winfo_height()
            expanded = min(width + 430, max(width, self.host.winfo_screenwidth() - 80))
            if expanded > width:
                self.host.geometry(f'{expanded}x{height}')
                self.expansion = (width, expanded)
        self.grid(row=0, column=1, rowspan=max(1, self.host.grid_size()[1]),
                  sticky='nsew', padx=(0, 10), pady=10)
        self.visible = True
        self.input.focus_set()

    def hide(self):
        self.grid_remove()
        self.visible = False
        if self.expansion:
            original, expanded = self.expansion
            if self.host.winfo_width() == expanded:
                self.host.geometry(f'{original}x{self.host.winfo_height()}')
            self.expansion = None

    def toggle(self):
        if self.visible:
            self.hide()
        else:
            self.activate()

    def append(self, text):
        self.output.configure(state='normal')
        self.output.insert('end', text)
        self.output.see('end')
        self.output.configure(state='disabled')

    def refresh_models(self):
        def work():
            try:
                r = requests.get('http://localhost:11434/api/tags', timeout=10)
                r.raise_for_status()
                self.events.put(('models', [m['name'] for m in r.json().get('models', [])]))
            except Exception as exc:
                self.events.put(('notice', '모델 목록 조회 실패: ' + str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def send(self):
        if self.busy:
            return
        text, model = self.input.get('1.0', 'end-1c').strip(), self.model.get().strip()
        if not text or not model:
            return
        instruction = ('한국어로 대화하며 사용자의 번역 요청을 도와주세요.' if self.mode.get() == '대화' else
                       '입력된 원문을 자연스러운 한국어로 번역하세요. 내용을 추가하거나 생략하지 마세요. 번역문만 답하세요.')
        messages = [{'role': 'system', 'content': instruction}, *self.history, {'role': 'user', 'content': text}]
        if sum(len(m['content']) for m in messages) > 24000:
            self.status.configure(text='대화가 길어졌습니다. 새 대화를 시작하거나 입력을 줄여 주세요.')
            return
        self.busy = True
        self.cancel = threading.Event()
        cancel = self.cancel
        self.send_button.configure(state='disabled')
        self.input.delete('1.0', 'end')
        self.append('\n사용자\n' + text + '\n\nAI\n')
        self.status.configure(text='응답 대기 중… 문서 번역과 함께 실행하면 느려질 수 있습니다.')
        def work():
            try:
                answer = stream_chat(model, messages, lambda token: self.events.put(('token', token)), cancel)
                if cancel.is_set():
                    raise RuntimeError('응답을 중지했습니다.')
                self.events.put(('done', (text, answer)))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        if self.closed:
            return
        try:
            for _ in range(200):
                kind, value = self.events.get_nowait()
                if kind == 'token':
                    if not self.cancel.is_set():
                        self.append(value)
                        self.status.configure(text='응답 수신 중…')
                elif kind in ('done', 'error'):
                    self.busy = False
                    self.send_button.configure(state='normal')
                    if kind == 'done' and self.cancel.is_set():
                        kind, value = 'error', '응답을 중지했습니다.'
                    if kind == 'done':
                        self.history.extend([{'role': 'user', 'content': value[0]}, {'role': 'assistant', 'content': value[1]}])
                        self.status.configure(text='응답 완료')
                    else:
                        self.append('\n[미완료] ' + value + '\n')
                        self.status.configure(text='미완료 응답은 다음 대화 맥락에 포함하지 않습니다.')
                elif kind == 'models' and value:
                    self.model.configure(values=value)
                elif kind == 'notice' and not self.busy:
                    self.status.configure(text=value)
        except queue.Empty:
            pass
        self.poll_job = self.after(80, self.poll)

    def stop(self):
        self.cancel.set()
        if self.busy:
            self.status.configure(text='중지 요청됨 · 연결 종료를 기다립니다.')

    def clear(self):
        if self.busy:
            self.status.configure(text='응답을 중지한 뒤 새 대화를 시작해 주세요.')
            return
        self.history.clear()
        self.output.configure(state='normal')
        self.output.delete('1.0', 'end')
        self.output.configure(state='disabled')

    def copy(self):
        if self.busy:
            self.status.configure(text='응답이 완료된 뒤 복사해 주세요.')
        elif self.history:
            self.clipboard_clear()
            self.clipboard_append(self.history[-1]['content'])

    def insert_context(self):
        value = self.context_provider()
        if value:
            self.input.insert('end', '\n' + value)

    def close(self):
        self.hide()

    def destroy(self):
        self.closed = True
        self.cancel.set()
        if self.poll_job is not None:
            self.after_cancel(self.poll_job)
            self.poll_job = None
        super().destroy()


def open_local_chat(parent, model='qwen3:14b', context_provider=None):
    panel = getattr(parent, '_local_chat', None)
    if panel is not None and panel.winfo_exists():
        panel.toggle()
        return panel
    parent._local_chat = LocalChatPanel(parent, model, context_provider)
    parent._local_chat.activate()
    return parent._local_chat
