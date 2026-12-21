"""Daily, per-process UTF-8 application logs, independent of the working folder."""
import atexit
import time
from datetime import datetime
import logging
import os
from pathlib import Path
import sys
import threading
from uuid import uuid4

LOG_ROOT = Path(__file__).resolve().parent.parent / 'Trans_Logs'
_lock = threading.RLock()
_handler = None


class DailySessionHandler(logging.Handler):
    def __init__(self, root=LOG_ROOT, clock=datetime.now, error_stream=None):
        super().__init__()
        self.root, self.clock = Path(root), clock
        self.error_stream = error_stream if error_stream is not None else sys.__stderr__
        self.session = f'{clock():%H%M%S_%f}_{os.getpid()}_{uuid4().hex[:8]}'
        self.path = None
        self.failure_reported = False
        self.recent_events = {}

    def emit(self, record):
        try:
            now = self.clock()
            folder = self.root / now.strftime('%Y-%m-%d')
            folder.mkdir(parents=True, exist_ok=True)
            self.path = folder / f'run_{self.session}.log'
            message = self.format(record)
            event_id = ''
            if record.name in ('translation', 'gui'):
                now_tick = time.monotonic()
                previous = self.recent_events.get(message)
                if previous and previous[0] != record.name and now_tick-previous[1] < 10:
                    identifier = previous[2]
                else:
                    identifier = uuid4().hex[:12]
                self.recent_events[message] = (record.name, now_tick, identifier)
                if len(self.recent_events) > 1024:
                    self.recent_events = {k:v for k,v in self.recent_events.items() if now_tick-v[1] < 10}
                event_id = f'[event:{identifier}] '
            with self.path.open('a', encoding='utf-8') as stream:
                stream.write(f'[{now:%Y-%m-%d %H:%M:%S}] [{record.levelname}] '
                             f'[{record.name}] {event_id}{message}\n')
            self.failure_reported = False
        except OSError as exc:
            # A full disk must not replace the original application error or recurse.
            if not self.failure_reported and self.error_stream is not None:
                self.error_stream.write(f'로그 저장 실패: {exc}\n')
                self.error_stream.flush()
            self.failure_reported = True


class LoggedStream:
    def __init__(self, original, level):
        self.original, self.level = original, level
        self.pending = {}
        self.lock = threading.RLock()
        self.active = threading.local()

    def write(self, text):
        if self.original is not None:
            self.original.write(text)
        if getattr(self.active, 'value', False):
            return len(text)
        with self.lock:
            self.active.value = True
            try:
                tid = threading.get_ident()
                parts = (self.pending.get(tid, '') + text).split('\n')
                self.pending[tid] = parts.pop()
                for line in parts:
                    if line.strip():
                        logging.getLogger('console').log(self.level, line.rstrip('\r'))
            finally:
                self.active.value = False
        return len(text)

    def flush(self):
        if self.original is not None:
            self.original.flush()
        with self.lock:
            for tid, line in list(self.pending.items()):
                if line:
                    logging.getLogger('console').log(self.level, line)
                self.pending.pop(tid, None)

    def isatty(self):
        return bool(self.original and self.original.isatty())

    @property
    def encoding(self):
        return getattr(self.original, 'encoding', 'utf-8')


def setup_runtime_logs(capture_console=False):
    global _handler
    with _lock:
        if _handler is None:
            _handler = DailySessionHandler(LOG_ROOT / 'tests' if ('pytest' in sys.modules or os.environ.get('PYTEST_CURRENT_TEST')) else LOG_ROOT)
            logging.getLogger().addHandler(_handler)
            logging.getLogger().setLevel(logging.INFO)
            logging.getLogger('application').info('프로그램 로그 시작 · PID %s · 로그 폴더 %s', os.getpid(), LOG_ROOT)
        if capture_console:
            if not isinstance(sys.stdout, LoggedStream):
                sys.stdout = LoggedStream(sys.stdout, logging.INFO)
            if not isinstance(sys.stderr, LoggedStream):
                sys.stderr = LoggedStream(sys.stderr, logging.ERROR)
        return _handler


def record_event(message, category='application'):
    setup_runtime_logs()
    text = str(message)
    level = logging.ERROR if '[ERROR]' in text else logging.WARNING if '[WARN]' in text else logging.INFO
    logging.getLogger(category).log(level, text)


def finish_logs():
    if _handler is not None:
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, LoggedStream):
                stream.flush()
        logging.getLogger('application').info('프로그램 종료')


atexit.register(finish_logs)
