import json
import os
import tempfile
from datetime import datetime
from typing import Optional, Dict, List, Any

class ProgressManager:
    """
    Handles the persistence and management of translation progress
    using a JSON metadata file (progress.json) within the output directory.
    """
    def __init__(self, output_dir: str, session_name: str):
        self.output_dir = output_dir
        self.progress_file = os.path.join(output_dir, "progress.json")
        self.session_name = session_name
        self.data: Dict[str, Any] = {
            "file_info": {},
            "chunks": []
        }

    def initialize_new_session(self, input_file: str, output_template: str, total_chunks: int):
        """Initializes a new progress tracking session."""
        self.data = {
            "file_info": {
                "input_file": input_file,
                "output_template": output_template,
                "timestamp": datetime.now().isoformat(),
                "total_chunks": total_chunks
            },
            "chunks": []
        }
        # Populate the chunks list with pending entries
        for i in range(total_chunks):
            self.data["chunks"].append({
                "index": i,
                "status": "pending",
                "source": "",
                "result": ""
            })
        self._save_to_disk()

    def load_progress(self) -> bool:
        if not os.path.exists(self.progress_file):
            return False
        try:
            with open(self.progress_file, encoding='utf-8') as stream:
                data = json.load(stream)
            if not isinstance(data, dict) or not isinstance(data.get('chunks'), list):
                raise ValueError('진행 기록은 객체와 chunks 목록이어야 합니다.')
            for i, chunk in enumerate(data['chunks']):
                if (not isinstance(chunk, dict) or type(chunk.get('index')) is not int
                        or chunk['index'] != i or chunk.get('status') not in
                        ('pending', 'in_progress', 'completed', 'failed', 'error')):
                    raise ValueError(f'진행 기록 {i + 1}번째 청크 형식 오류')
                if data.get('schema_version') == 2:
                    ids = chunk.get('element_ids')
                    translations = chunk.get('translations')
                    if (not isinstance(ids, list) or any(not isinstance(k, str) for k in ids)
                            or not isinstance(translations, dict)
                            or any(not isinstance(k, str) or not isinstance(v, str)
                                   for k, v in translations.items())):
                        raise ValueError(f'진행 기록 {i + 1}번째 영역/번역 형식 오류')
            self.data = data
            return True
        except (ValueError, TypeError) as exc:
            from pathlib import Path
            from uuid import uuid4
            path = Path(self.progress_file)
            backup = path.with_name(path.name + '.corrupt-' + uuid4().hex + '.bak')
            backup.write_bytes(path.read_bytes())
            self.data = {}
            import logging
            logging.getLogger(__name__).warning('진행 기록 손상: %s · 보존: %s · 영역 캐시로 다시 준비합니다.', exc, backup)
            return False
        except OSError as exc:
            raise OSError(f'진행 기록을 읽을 수 없습니다. 파일을 보존했습니다: {self.progress_file}: {exc}') from exc

    def prepare_spatial_session(self, signature: str, input_file: str, batches):
        """Reuse results only when source bytes, model, glossary and batch IDs match."""
        previous = self.data if self.load_progress() else {}
        expected_ids = [[element.element_id for element in batch] for batch in batches]
        if (previous.get("schema_version") == 2 and previous.get("signature") == signature
                and [c.get("element_ids") for c in previous.get("chunks", [])] == expected_ids):
            self.data = previous
            return
        self.data = {"schema_version": 2, "signature": signature,
            "file_info": {"input_file": os.path.abspath(input_file), "total_chunks": len(batches)},
            "chunks": [{"index": i, "status": "pending", "element_ids": ids,
                        "translations": {}, "result": ""} for i, ids in enumerate(expected_ids)]}
        self._save_to_disk()

    def save_spatial_batch(self, index: int, status: str, translations=None, error=None):
        chunk = self.data["chunks"][index]
        chunk["status"] = status
        if translations is not None:
            chunk["translations"] = translations
        if status == "completed":
            chunk["result"] = f"chunk_{index + 1}.md"
        chunk["error"] = error
        self._save_to_disk()


    def add_chunk_metadata(self, index: int, source_text: str):
        """Adds a new chunk to the tracking list before processing starts."""
        for chunk in self.data["chunks"]:
            if chunk["index"] == index:
                return

        chunk_entry = {
            "index": index,
            "status": "pending",
            "source": source_text,
            "result": ""
        }
        self.data["chunks"].append(chunk_entry)
        self._save_to_disk()

    def update_chunk_status(self, index: int, status: str, result_text: str = ""):
        """Updates the status and result of a specific chunk."""
        for chunk in self.data["chunks"]:
            if chunk["index"] == index:
                chunk["status"] = status
                if result_text:
                    chunk["result"] = result_text
                break
        self._save_to_disk()

    def get_next_pending_chunk(self) -> Optional[Dict[str, Any]]:
        """Returns the next chunk that needs processing."""
        for chunk in self.data["chunks"]:
            if chunk["status"] in ["pending", "in_progress"]:
                return chunk
        return None

    def get_all_chunks(self) -> List[int]:
        """Returns the list of chunk indices."""
        return [chunk["index"] for chunk in self.data["chunks"]]

    def get_chunk_by_index(self, index: int) -> Optional[Dict[str, Any]]:
        """Returns the chunk data for a particular index."""
        for chunk in self.data["chunks"]:
            if chunk["index"] == index:
                return chunk
        return None

    def verify_chunks_on_disk(self, min_size_bytes: int = 10) -> List[int]:
        """
        Verifies if all completed chunks actually exist and are not empty.
        Returns a list of missing or invalid chunk indices.
        """
        invalid_indices = []
        chunks_dir = os.path.join(self.output_dir, "chunks")

        if not os.path.exists(chunks_dir):
            return [chunk["index"] for chunk in self.data["chunks"] if chunk["status"] == "completed"]

        for chunk in self.data["chunks"]:
            if chunk["status"] == "completed":
                chunk_filename = chunk.get("result", "")
                file_path = os.path.join(chunks_dir, chunk_filename)
                
                if not chunk_filename or not os.path.exists(file_path):
                    invalid_indices.append(chunk["index"])
                elif os.path.getsize(file_path) < min_size_bytes:
                    invalid_indices.append(chunk["index"])
                    
        return invalid_indices

    def _save_to_disk(self):
        """Performs an atomic write to the progress file."""
        os.makedirs(self.output_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(dir=self.output_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, indent=4, ensure_ascii=False)
            os.replace(temp_path, self.progress_file)
        except (OSError, TypeError) as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            print(f"Error saving progress: {type(e).__name__}: {e}")
            raise IOError(f"Failed to save progress atomically: {e}")
        except Exception as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            import traceback
            print(f"Unexpected error during atomic save: {type(e).__name__}: {e}\n{traceback.format_exc()}")
            raise IOError(f"Unexpected error saving progress: {e}")

    def __repr__(self):
        return f"<ProgressManager(session={self.session_name}, file={self.progress_file})>"


class OutputDirectoryLock:
    """OS-owned lock: automatically released even if the process is terminated."""
    def __init__(self, folder):
        from pathlib import Path
        self.path = Path(folder) / '.translation.lock'
        self.stream = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(self.path, 'a+b')
        try:
            if self.path.stat().st_size == 0:
                stream.write(b'0'); stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise RuntimeError(f'같은 결과 폴더에서 다른 번역 작업이 실행 중이거나 잠금을 얻을 수 없습니다: {self.path.parent}') from exc
        self.stream = stream
        return self

    def __exit__(self, *args):
        self.stream.close()
        self.stream = None
