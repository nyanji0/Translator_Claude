import re
import os
import traceback
import logging
from typing import List

class MarkdownChunker:
    def __init__(self, chunk_prefix: str = "chunk_", max_chunk_size: int = 10000):
        self.chunk_prefix = chunk_prefix
        self.MAX_CHUNK_SIZE = max_chunk_size

    def count_chunks(self, file_path: str) -> int:
        """
        Quickly counts the number of chunks that will be yielded by split_by_headers.
        This is used to avoid double-iteration over large files.
        """
        header_pattern = re.compile(r'^#+\s.*')
        count = 0
        current_chunk_lines = []
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    if header_pattern.match(line.strip()):
                        if current_chunk_lines:
                            chunk_text = "".join(current_chunk_lines).strip()
                            count += len(self._intelligent_split(chunk_text))
                            current_chunk_lines = []
                    current_chunk_lines.append(line)
                if current_chunk_lines:
                    chunk_text = "".join(current_chunk_lines).strip()
                    count += len(self._intelligent_split(chunk_text))
            return count
        except OSError as e:
            print(f"[MarkdownChunker] Error counting chunks in {file_path}: {type(e).__name__}: {e}")
            return 0
        except Exception as e:
            logging.error(f"[MarkdownChunker] Unexpected error counting chunks in {file_path}: {type(e).__name__}: {e}\n{traceback.format_exc()}")
            return 0

    def split_by_headers(self, file_path: str) -> List[str]:
        """
        Split markdown content by headers (#, ##, ###, etc.).
        If *file_path* is an existing file path, read the file; otherwise treat the
        argument as a markdown string.  Returns a list of chunks.
        """
        header_pattern = re.compile(r'^#+\s.*')
        current_chunk_lines = []
        total_chunks = 0
        total_chars = 0
        chunks: List[str] = []

        # Determine source text
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    content_text = f.read()
            except Exception as e:
                logging.error(f"[MarkdownChunker] Error reading file {file_path}: {type(e).__name__}: {e}")
                return []
        else:
            content_text = file_path

        for line in content_text.splitlines(keepends=True):
            if header_pattern.match(line.strip()):
                if current_chunk_lines:
                    chunk_text = "".join(current_chunk_lines).strip()
                    for sub_chunk in self._intelligent_split(chunk_text):
                        total_chunks += 1
                        total_chars += len(sub_chunk)
                        chunks.append(sub_chunk)
                    current_chunk_lines = []
                current_chunk_lines.append(line)
            else:
                current_chunk_lines.append(line)

        if current_chunk_lines:
            chunk_text = "".join(current_chunk_lines).strip()
            for sub_chunk in self._intelligent_split(chunk_text):
                total_chunks += 1
                total_chars += len(sub_chunk)
                chunks.append(sub_chunk)

        if total_chunks > 0:
            avg_size = total_chars / total_chunks
            print(f"[MarkdownChunker] Stats: {total_chunks} chunks, avg {avg_size:.2f} chars/chunk")

        return chunks

    def _intelligent_split(self, text: str) -> List[str]:
        """
        Implement Layer 3: Context-aware fallback splitting.
        Ensures no single chunk exceeds self.MAX_CHUNK_SIZE and protects special tokens.
        Uses an index-based approach to avoid heavy string slicing.
        """
        if len(text) <= self.MAX_CHUNK_SIZE:
            return [text]

        # Pattern for special tokens like [[IMG_TOKEN_123]]
        token_pattern = re.compile(r'\[\[\s*IMG_TOKEN_\d+\s*\]\]')

        sub_chunks = []
        start_idx = 0
        n = len(text)

        while (n - start_idx) > self.MAX_CHUNK_SIZE:
            # Search window: from the current start to the threshold
            search_limit = start_idx + self.MAX_CHUNK_SIZE

            # 1. Try Paragraph Break (\n\n)
            split_idx = text.rfind("\n\n", start_idx, search_limit)

            # 2. Try Line Break (\n)
            if split_idx == -1:
                split_idx = text.rfind("\n", start_idx, search_limit)

            # 3. Hard Split (Character limit)
            if split_idx == -1:
                split_idx = search_limit

            # --- PROTECT SPECIAL TOKENS ---
            # If split_idx falls inside a special token, move it to the end of that token
            for match in token_pattern.finditer(text, start_idx, search_limit + 50):
                if match.start() < split_idx < match.end():
                    split_idx = match.end()
                    break
            # ------------------------------

            # Extract the chunk
            chunk_to_yield = text[start_idx:split_idx].strip()
            if chunk_to_yield:
                sub_chunks.append(chunk_to_yield)

            # Move start_idx to the end of the split, then skip leading whitespace
            new_start = split_idx
            while new_start < n and text[new_start].isspace():
                new_start += 1
            start_idx = new_start

        # Add the final remaining part
        final_chunk = text[start_idx:].strip()
        if final_chunk:
            sub_chunks.append(final_chunk)

        return sub_chunks

if __name__ == "__main__":
    # Simple test
    test_file = "data/input/test_doc.txt"
    os.makedirs(os.path.dirname(test_file), exist_ok=True)
    with open(test_file, "w", encoding="utf-8") as f:
        f.write("# Header 1\nContent 1\n## Header 2\nContent 2")

    print(f"Testing with: {test_file}")
    chunker = MarkdownChunker()
    try:
        chunks = chunker.split_by_headers(test_file)
        print(f"Number of chunks: {len(chunks)}")
        for i, chunk in enumerate(chunks):
            print(f"--- Chunk {i} ---")
            print(chunk)
    except Exception as e:
        print(f"Failed: {e}")
