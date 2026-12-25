import requests
import re
import json
import logging
import time
import queue
import threading
import socket
from typing import Callable, Optional

class OutputTokenLimitError(RuntimeError):
    """The model explicitly stopped at its output budget; partial text is unsafe."""


class RepetitionLimitError(OutputTokenLimitError):
    """Ollama aborted a repeated generation; reuse bounded input reduction."""


def split_output_text(text):
    """Split near the midpoint, preserving every character and preferring boundaries."""
    middle = len(text) // 2
    boundaries = [m.end() for m in re.finditer(r'\n+|[。！？.!?]\s*|\s+', text)
                  if len(text) // 4 <= m.end() <= len(text) * 3 // 4]
    cut = min(boundaries, key=lambda n: abs(n - middle)) if boundaries else middle
    return [text[:cut], text[cut:]]


class OllamaTranslator:
    _reader_lock = threading.Lock()
    _active_readers = set()
    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "llama3",
        options=None, output_format=None, think=None, max_seconds=600, max_chars=100000
    ):
        self.options = dict(options or {})
        self.output_format, self.think = output_format, think
        self.keep_alive = None
        self.max_seconds, self.max_chars = max_seconds, max_chars
        self.cancel_check = None
        self.last_response = ""
        self.last_metrics = {}
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_url = f"{self.base_url}/api/generate"
        self.tags_url = f"{self.base_url}/api/tags"

    def list_models(self) -> list[str]:
        """Fetches the list of installed models from Ollama."""
        try:
            response = requests.get(self.tags_url, timeout=(5, 15))
            response.raise_for_status()
            data = response.json()
            return [m["name"] for m in data.get("models", [])]
        except (requests.exceptions.RequestException, json.JSONDecodeError) as e:
            print(f"Error fetching models from Ollama: {type(e).__name__}: {e}")
            return []
        except Exception as e:
            import traceback
            print(f"Unexpected error fetching models from Ollama: {type(e).__name__}: {e}\n{traceback.format_exc()}")
            return []

    def translate(self, prompt: str, glossary: dict = None, progress_callback: Callable[[int], None] = None) -> str:
        """Send a prompt to the Ollama model for translation."""
        return self.generate_stream(prompt, glossary, progress_callback)

    def _cancelable_lines(self, payload, api_url=None):
        # The reader owns/ closes its response; never block the UI worker on close.
        with self._reader_lock:
            if self.api_url in self._active_readers:
                raise RuntimeError('이전 모델 연결 정리 중입니다. 잠시 후 다시 시작하세요.')
            self._active_readers.add(self.api_url)
        active_response = []
        messages = queue.Queue(maxsize=16)
        stopped = threading.Event()
        def publish(item):
            while not stopped.is_set():
                try:
                    messages.put(item, timeout=.1)
                    return
                except queue.Full:
                    pass
        def read():
            response = None
            try:
                response = requests.post(api_url or self.api_url, json=payload, stream=True, timeout=(10, 180))
                active_response.append(response)
                response.raise_for_status()
                for line in response.iter_lines():
                    if stopped.is_set():
                        break
                    publish(('line', line))
            except Exception as exc:
                publish(('error', exc))
            finally:
                try:
                    if response is not None:
                        response.close()
                finally:
                    with self._reader_lock:
                        self._active_readers.discard(self.api_url)
                    publish(('done', None))
        reader = threading.Thread(target=read, daemon=True)
        try:
            reader.start()
        except Exception:
            with self._reader_lock:
                self._active_readers.discard(self.api_url)
            raise
        deadline = time.monotonic() + self.max_seconds
        try:
            while True:
                self.cancel_check()
                if time.monotonic() > deadline:
                    raise RuntimeError(f'모델 요청이 {self.max_seconds}초 제한을 초과했습니다.')
                try:
                    kind, value = messages.get(timeout=.1)
                except queue.Empty:
                    continue
                if kind == 'error':
                    raise value
                if kind == 'done':
                    break
                yield value
        finally:
            stopped.set()
            # Interrupt the socket read before Response.close(), which can wait on its lock.
            if reader.is_alive() and active_response:
                try:
                    sock = active_response[0].raw._fp.fp.raw._sock
                    if isinstance(sock, socket.socket):
                        sock.shutdown(socket.SHUT_RDWR)
                except (AttributeError, OSError):
                    pass  # Keep the restart gate until the transport timeout releases it.
            reader.join(timeout=.3)

    @staticmethod
    def repeated_tail(text):
        """Stop only a long identical-line loop; ordinary repeated words are valid."""
        lines = [line.strip() for line in text[-4096:].splitlines() if line.strip()]
        if len(lines) < 9:
            return False
        # The last streamed line may be incomplete.
        tail = lines[-9:-1]
        return len(set(tail)) == 1 and len(tail[0]) >= 8 and sum(map(len, tail)) >= 120

    def generate_stream(self, prompt: str, glossary: dict = None, progress_callback: Callable[[int], None] = None) -> str:
        """Send a prompt to the Ollama model for translation using streaming."""
        full_prompt = prompt
        payload = {
            "model": self.model,
            "prompt": full_prompt,
            "stream": True
        }

        api_url = self.api_url
        if isinstance(prompt, dict) and 'messages' in prompt:
            payload.pop('prompt')
            payload['messages'] = prompt['messages']
            api_url = f'{self.base_url}/api/chat'
        if self.options:
            payload['options'] = self.options
        if self.output_format is not None:
            payload['format'] = self.output_format
        if self.think is not None:
            payload['think'] = self.think
        if getattr(self, 'keep_alive', None) is not None:
            payload['keep_alive'] = self.keep_alive
        started = time.monotonic()
        self.last_response = ""
        self.last_metrics = {}
        received_chars = 0
        full_response = []
        response_tail = ""
        response = None
        completed = False
        try:
            if self.cancel_check:
                lines = self._cancelable_lines(payload) if api_url == self.api_url else self._cancelable_lines(payload, api_url)
            else:
                response = requests.post(api_url or self.api_url, json=payload, stream=True, timeout=(10, 180))
                response.raise_for_status()
                lines = response.iter_lines()
            tokens_received = 0
            for line in lines:
                if time.monotonic() - started > self.max_seconds:
                    raise RuntimeError(f"모델 요청이 {self.max_seconds}초 제한을 초과했습니다. 모델 크기와 GPU 사용 상태를 확인하세요.")
                if line:
                    chunk_data = json.loads(line.decode("utf-8"))
                    if chunk_data.get("error"):
                        if 'token repeat limit reached' in str(chunk_data['error']).lower():
                            self.last_response = ''.join(full_response)
                            raise RepetitionLimitError(f"Ollama 반복 생성 제한: {chunk_data['error']}")
                        raise RuntimeError(f"Ollama 오류: {chunk_data['error']}")
                    if 'message' in chunk_data:
                        chunk_data['response'] = chunk_data['message'].get('content', '')
                        chunk_data['thinking'] = chunk_data['message'].get('thinking', '')
                    received_chars += len(chunk_data.get('response', '')) + len(chunk_data.get('thinking', ''))
                    if received_chars > self.max_chars:
                        raise RuntimeError('모델 응답이 허용 길이를 초과했습니다. 반복 생성 가능성이 있어 중단합니다.')
                    if chunk_data.get("thinking") and progress_callback:
                        progress_callback(tokens_received)
                    if chunk_data.get("response"):
                        token = chunk_data["response"]
                        full_response.append(token)
                        response_tail = (response_tail + token)[-4096:]
                        if self.repeated_tail(response_tail):
                            raise RepetitionLimitError('동일한 응답 줄이 반복되어 생성을 조기 중단했습니다.')
                        tokens_received += 1
                        if progress_callback:
                            progress_callback(tokens_received)
                    if chunk_data.get("done"):
                        self.last_metrics = {key: chunk_data[key] for key in (
                            'load_duration', 'prompt_eval_duration', 'eval_duration',
                            'prompt_eval_count', 'eval_count', 'done_reason') if key in chunk_data}
                        if chunk_data.get('done_reason') == 'length':
                            raise OutputTokenLimitError('모델 출력 토큰 제한에 도달했습니다. 불완전한 응답은 저장하지 않습니다. 추출 구간을 줄이거나 다른 모델을 사용하세요.')
                        completed = True
                        break
            if not completed or not "".join(full_response).strip():
                raise RuntimeError("Ollama 응답이 완료되지 않았거나 비어 있습니다.")
            return "".join(full_response).strip()
        except requests.exceptions.RequestException as e:
            logging.warning(f"Ollama API not reachable: {type(e).__name__}: {e}")
            raise
        except json.JSONDecodeError as e:
            logging.error(f"JSON decode error from Ollama: {type(e).__name__}: {e}")
            raise

        finally:
            if self.cancel_check and 'lines' in locals():
                lines.close()
            self.last_response = "".join(full_response)
            if response is not None:
                response.close()

if __name__ == "__main__":
    # Simple test
    translator = OllamaTranslator()
    test_prompt = "Translate the following text to Korean: 'The dragon sleeps in the deep cave.'"
    print(f"Prompt: {test_prompt}")
    print(f"Result: {translator.translate(test_prompt)}")


class RequestProgress:
    """Ten-step estimate, never claim completion before response validation."""
    def __init__(self, log, stage, current, total, source_chars, cancel_check):
        self.log = log or (lambda message: None)
        self.base = dict(stage=stage, current=current, total=total)
        self.expected = max(100, source_chars // 2)
        self.cancel_check = cancel_check
        self.offset, self.weight = 0., 1.
        self.last_emit = 0
        self.last_step = -1

    def emit(self, state, tokens=0, attempt=1):
        step = 10 if state == 'completed' else min(9, int(tokens / self.expected * 10))
        ratio = self.offset + self.weight * step / 10
        if state == 'completed' and ratio < 1:
            state = 'receiving'
        now = time.monotonic()
        if state != 'receiving' or step != self.last_step or now - self.last_emit >= 1:
            self.log('REQUEST_PROGRESS:' + json.dumps(dict(self.base, state=state,
                ratio=round(ratio * 10) / 10 if state == 'completed' else min(.9, int(ratio * 10) / 10), tokens=tokens, attempt=attempt), ensure_ascii=False))
            self.last_step, self.last_emit = step, now

    def start(self, attempt):
        self.attempt = attempt
        self.emit('waiting', attempt=attempt)

    def receive(self, tokens):
        self.cancel_check()
        self.emit('receiving', tokens, self.attempt)

    def complete(self):
        self.emit('completed', attempt=self.attempt)

    def segment(self, index, total, source_chars):
        child = RequestProgress(self.log, self.base['stage'], self.base['current'],
                                self.base['total'], source_chars, self.cancel_check)
        child.offset, child.weight = self.offset + self.weight * index / total, self.weight / total
        child.base.update(part=index + 1, parts=total)
        return child
