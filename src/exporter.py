from src.pdf_image_ink import protected_rects
import os
import glob
import re
import asyncio
import nest_asyncio
import json
import markdown
import traceback
import logging
import tempfile
from pathlib import Path
from dataclasses import replace
from docx import Document
from docx.shared import Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from playwright.async_api import async_playwright

# PDF generation and spatial data handling
import fitz  # PyMuPDF
from src.models import ElementType
from src.pdf_vertical import vertical_plan, draw_vertical, extracted_vertical, VERTICAL_FORMS, panel_expansion_candidates
from src.pdf_links import plan_links, detach_links, restore_links, link_signature


def translated_filename(source, extension):
    """Replace a terminal source label; keep names in the middle unchanged."""
    stem = Path(source).stem
    converted, count = re.subn(r'원본(?=[)\]）】]?$)', '번역본', stem)
    if count:
        return converted + extension
    return stem + ('_번역본' if extension.lower() == '.pdf' else '_translated') + extension


def korean_word_html(body):
    """Keep Korean words together without changing text or touching HTML tags."""
    parts = re.split(r'(<[^>]*>)', body)
    return ''.join(part if part.startswith('<') else re.sub(
        r'[가-힣]{2,}', lambda m: '<span style="white-space:nowrap">' + m[0] + '</span>', part)
        for part in parts)

class MarkdownMerger:
    def __init__(self):
        pass

    def merge_chunks(self, chunk_dir: str, output_path: str) -> str:
        """
        Reads all chunk_*.md files in the given directory, sorts them by index,
        and merges them into a single markdown file using append mode.
        """
        chunk_pattern = os.path.join(chunk_dir, "chunk_*.md")
        chunk_files = glob.glob(chunk_pattern)

        def get_chunk_index(filepath):
            filename = os.path.basename(filepath)
            match = re.search(r'chunk_(\d+)\.md', filename)
            return int(match.group(1)) if match else float('inf')

        chunk_files.sort(key=get_chunk_index)

        if not chunk_files:
            logging.error(f"[오류] {chunk_dir}에서 청크를 찾을 수 없습니다.")
            return ""

        with open(output_path, "w", encoding="utf-8") as outfile:
            for file_path in chunk_files:
                with open(file_path, "r", encoding="utf-8") as infile:
                    for line in infile:
                        outfile.write(line)
                    outfile.write("\n\n")

        return output_path

class BatchExporter:
    def __init__(self, merger: MarkdownMerger):
        self.merger = merger

    def export_all(self, chunk_dir: str, output_base_path: str) -> bool:
        md_path = f"{output_base_path}.md"
        txt_path = f"{output_base_path}.txt"

        merged_md = self.merger.merge_chunks(chunk_dir, md_path)
        if not merged_md:
            return False

        try:
            with open(merged_md, "r", encoding="utf-8") as f_in, \
                 open(txt_path, "w", encoding="utf-8") as f_out:
                for line in f_in:
                    plain_line = re.sub(r'[#*`>\[\]()]', '', line)
                    f_out.write(plain_line)
        except Exception as e:
            logging.error(f"[오류] 텍스트 버전 생성 실패: {type(e).__name__}: {e}")
            return False
        return True

class DocxExporter:
    def __init__(self):
        pass

    def export_from_markdown(self, markdown_file_path: str, output_path: str, base_dir: str = "."):
        doc = Document()
        is_in_code_block = False
        is_in_table = False
        code_buffer = []
        table_buffer = []

        with open(markdown_file_path, "r", encoding="utf-8") as f:
            for line in f:
                stripped_line = line.strip()
                if stripped_line.startswith("```"):
                    if is_in_code_block:
                        p = doc.add_paragraph()
                        run = p.add_run("\n".join(code_buffer))
                        run.font.name = 'Courier New'
                        run.font.size = Pt(9)
                        is_in_code_block = False
                        code_buffer = []
                    else:
                        is_in_code_block = True
                    continue
                if is_in_code_block:
                    code_buffer.append(stripped_line)
                    continue
                if stripped_line.startswith("|"):
                    if not is_in_table:
                        is_in_table = True
                    table_buffer.append(stripped_line)
                    continue
                else:
                    if is_in_table:
                        process_table_buffer(table_buffer, doc)
                        is_in_table = False
                        table_buffer = []
                image_pattern = re.compile(r"!\[(?P<alt>.*?)\]\((?P<path>.*?)\)")
                img_match = image_pattern.search(stripped_line)
                if img_match:
                    img_rel_path = img_match.group("path")
                    full_img_path = os.path.normpath(os.path.join(base_dir, img_rel_path))
                    try:
                        base_abs = os.path.abspath(base_dir)
                        img_abs = os.path.abspath(full_img_path)
                        if not img_abs.startswith(base_abs):
                            raise ValueError(f"Security violation: Image path {img_rel_path} is outside the allowed directory.")
                        if os.path.exists(full_img_path):
                            try:
                                doc.add_picture(full_img_path)
                            except Exception as e:
                                import traceback
                                doc.add_paragraph(f"[이미지 로드 오류: {e}\n{traceback.format_exc()}")
                        else:
                            doc.add_paragraph(f"[이미지를 찾을 수 없음: {img_rel_path}]")
                    except Exception as e:
                        import traceback
                        doc.add_paragraph(f"[이미지 오류: {e}\n{traceback.format_exc()}")
                    continue
                if stripped_line.startswith("# "):
                    doc.add_heading(self.trunc_prefix(stripped_line, 2), level=1)
                elif stripped_line.startswith("## "):
                    doc.add_heading(self.trunc_prefix(stripped_line, 3), level=2)
                elif stripped_line.startswith("### "):
                    doc.add_heading(self.trunc_prefix(stripped_line, 4), level=3)
                elif stripped_line.startswith("> "):
                    quote = doc.add_paragraph(stripped_line[2:])
                    quote.paragraph_format.left_indent = Pt(12)
                elif stripped_line.startswith("* ") or stripped_line.startswith("- "):
                    doc.add_paragraph(stripped_line[2:], style='List Bullet')
                else:
                    doc.add_paragraph(stripped_line)
        if is_in_code_block and code_buffer:
            p = doc.add_paragraph()
            run = p.add_run("\n".join(code_buffer))
            run.font.name = 'Courier New'
            run.font.size = Pt(9)
        if is_in_table and table_buffer:
            process_table_buffer(table_buffer, doc)
        doc.save(output_path)

    def trunc_prefix(self, s, n):
        return s[n:]


def process_table_buffer(table_buffer, doc):
    data_lines = [l for l in table_buffer if not re.match(r'^\|[:\- ]+\|', l)]
    if data_lines:
        rows = []
        for dl in data_lines:
            cells = [c.strip() for c in dl.split('|') if c.strip()]
            if cells:
                rows.append(cells)
        if rows:
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            table.style = 'Table Grid'
            for r_idx, row_data in enumerate(rows):
                for c_idx, cell_text in enumerate(row_data):
                    if c_idx < len(table.columns):
                        table.cell(r_idx, c_idx).text = cell_text

class PdfExporter:
    def __init__(self):
        pass

    def export_from_markdown(self, markdown_file_path: str, output_path: str, base_dir: str = ".") -> bool:
        nest_asyncio.apply()
        try:
            p_path = Path(markdown_file_path)
            if not p_path.exists():
                logging.error(f"[오류] 마크다운 파일을 찾을 수 없습니다: {markdown_file_path}")
                return False
            with open(p_path, "r", encoding="utf-8") as f:
                html_body = markdown.markdown(f.read(), extensions=['extra', 'tables', 'fenced_code'])
            img_token_pattern = re.compile(r'\[\[IMG_TOKEN_(\d+)\]\]')
            html_body = img_token_pattern.sub(r'<img src="images/img_\1.png">', html_body)
            img_tag_pattern = re.compile(r'<img\s+[^>]*src="([^\"]*)"[^>]*>')
            def replace_img_path(match):
                original_src = match.group(1)
                if not original_src.startswith(('http', 'https', 'data:')):
                    abs_path = (Path(base_dir) / original_src).resolve()
                    file_uri = abs_path.as_uri()
                    return match.group(0).replace(original_src, file_uri)
                return match.group(0)
            html_body = img_tag_pattern.sub(replace_img_path, html_body)
            font_file_path = os.path.join(base_dir, "fonts", "NanumGothic-Regular.ttf")
            if os.path.exists(font_file_path):
                font_uri = Path(font_file_path).as_uri()
                font_css = f"@font-face {{font-family: 'NanumGothic'; src: url('{font_uri}') format('truetype');}}"
            else:
                font_css = ""
            full_html = f"""
<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<style>
{font_css}
body {{
    font-family: 'NanumGothic', sans-serif;
    line-height: 1.6;
    color: #333;
    max-width: 800px;
    margin: auto;
    padding: 20px;
}}
@page {{
    size: A4;
    margin: 2cm;
}}
table {{
    border-collapse: collapse;
    width: 100%;
    margin-bottom: 1rem;
}}
th, td {{
    border: 1px solid #ddd;
    padding: 8px;
    text-align: left;
}}
th {{
    background-color: #f2f2f2;
}}
img {{
    max-width: 100%;
    height: auto;
    display: block;
    margin: 10px auto;
}}
code {{
    background-color: #f4f4f4;
    padding: 2px 4px;
    border-radius: 4px;
    font-family: 'Courier New', Courier, monospace;
}}
pre {{
    background-color: #f4f4f4;
    padding: 10px;
    border-radius: 4px;
    overflow-x: auto;
}}
pre code {{
    background-color: transparent;
    padding: 0;
}}
blockquote {{
    border-left: 5px solid #ccc;
    margin: 1.5em 10px;
    padding: 0.5em 10px;
    font-style: italic;
    color: #666;
}}
</style>
</head>
<body>
{html_body}
</body>
</html>
"""
            with tempfile.NamedTemporaryFile(mode='w', suffix='.html', encoding='utf-8', delete=False) as tmp:
                tmp.write(full_html)
                tmp_path = tmp.name
            try:
                asyncio.run(self._render_pdf(tmp_path, output_path))
                return True
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as e:
            logging.error(f"[오류] PDF 내보내기 중 예외 발생: {type(e).__name__}: {e}\n{traceback.format_exc()}")
            return False

    async def _render_pdf(self, html_file_path: str, output_path: str):
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            file_uri = Path(html_file_path).as_uri()
            await page.goto(file_uri)
            await page.wait_for_load_state("networkidle")
            await page.pdf(path=output_path, format="A4", print_background=True)
            await browser.close()

class LayoutReviewRequired(RuntimeError):
    def __init__(self, issues, report_path=None):
        self.issues = issues
        self.report_path = report_path
        details = "; ".join(
            f"{item.get('page') or '-'}페이지 {item.get('element_id', '')}: {item['reason']}"
            for item in issues[:4]
        )
        super().__init__(f"PDF 검토 필요 ({len(issues)}건): {details}"
                         + (f"\n검토 기록: {report_path}" if report_path else ""))


def write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


class SpatialExporter:
    """Replace only text in the original PDF; never reconstruct page artwork.

    Strict publication: preflight and rendering must pass before atomically
    replacing the destination. Unsupported layers, overlap and overflow are
    reported rather than silently losing content. The original is never saved.
    """

    def __init__(self, font_path=None, min_font_size=5.0, min_scale=0.7):
        if min_font_size <= 0 or not 0 < min_scale <= 1:
            raise ValueError("min_font_size는 양수, min_scale은 0 초과 1 이하여야 합니다.")
        self.font_path = font_path
        self.min_font_size = min_font_size
        self.min_scale = min_scale
        self._fit_cache = {}

    def _probe_fit(self, rect, body, css, archive, scale_low, font_digest):
        """Reuse only pure text measurement; page geometry/safety checks still run."""
        key = (rect.width, rect.height, body, css, scale_low, font_digest, fitz.VersionBind)
        if key not in self._fit_cache:
            with fitz.open() as probe:
                trial = probe.new_page(width=rect.width, height=rect.height)
                result = trial.insert_htmlbox(trial.rect, body, css=css, archive=archive, scale_low=scale_low)
                if result[0] >= 0:
                    # Some renderer versions report success while dropping the
                    # last wrapped word. Require complete text in the probe too,
                    # so ordinary free-space fitting can retry before final save.
                    import html
                    import unicodedata
                    normalize = lambda s: ''.join(unicodedata.normalize('NFKC', s).split())
                    expected = html.unescape(re.sub(r'<[^>]*>', '', body))
                    if normalize(expected) not in normalize(trial.get_text()):
                        result = (-1, result[1])
            if len(self._fit_cache) >= 4096:
                self._fit_cache.clear()
            self._fit_cache[key] = result
        return self._fit_cache[key]

    def _trim_growth(self, candidate, original, spare, body, css, archive, scale_low, font_digest):
        """Do not reserve unused whitespace after successful expansion."""
        if spare <= 1 or candidate.y1 <= original.y1:
            return candidate
        trimmed = fitz.Rect(candidate)
        trimmed.y1 = max(original.y1, candidate.y1 - spare + 1)
        remaining, _ = self._probe_fit(trimmed, body, css, archive, scale_low, font_digest)
        return trimmed if remaining >= 0 else candidate

    @staticmethod
    def _visible_change(before, after, rect=None):
        """Stop at first visible sample; never scan/copy entire raster per glyph."""
        if (before.width, before.height, before.n, before.x, before.y) != (after.width, after.height, after.n, after.x, after.y):
            raise ValueError('표시 검사 이미지의 크기가 다릅니다.')
        box = fitz.IRect(after.x, after.y, after.x + after.width, after.y + after.height)
        if rect is not None:
            box &= fitz.Rect(rect).irect
        if box.is_empty:
            return False
        a, b = before.samples_mv, after.samples_mv
        for y in range(box.y0, box.y1):
            start = (y - after.y) * after.stride + (box.x0 - after.x) * after.n
            end = start + box.width * after.n
            if any(abs(x-z) > 8 for x,z in zip(a[start:end], b[start:end])):
                return True
        return False

    @staticmethod
    def supports_title_body(metadata):
        spans = [s for s in metadata.get('spans', []) if s.get('text', '').strip()]
        return (len(spans) >= 2 and spans[0].get('color') == 0xffffff
                and any(s.get('color') != 0xffffff for s in spans[1:]))

    @staticmethod
    def _layout_elements(elements):
        """Keep translation IDs/cache stable; restore side-by-side lines at export."""
        result = []
        for el in elements:
            if el.element_type == ElementType.IMAGE:
                continue
            spans = [s for s in el.metadata.get('spans', []) if s.get('text', '').strip()]
            # Preserve an explicit translated label/body separator across contrasting colors.
            if len(spans) >= 2 and spans[0].get('color') == 0xffffff:
                cut = next((i for i,s in enumerate(spans) if s.get('color') != 0xffffff), None)
                parts = el.metadata.get('translation_layout_parts')
                if not (isinstance(parts, list) and len(parts) == 2 and all(isinstance(x,str) and x.strip() for x in parts)):
                    parts = re.split(r'[:：]\s*', el.content.strip(), maxsplit=1)
                else:
                    # Explicit mapping must still describe this exact translation.
                    remaining = el.content.strip()[len(parts[0]):].lstrip(' :：\n\t')
                    if not el.content.strip().startswith(parts[0]) or remaining != parts[1]:parts = []
                if cut and len(parts) == 2 and all(parts):
                    for index, (group, content) in enumerate(zip((spans[:cut], spans[cut:]), parts)):
                        box = fitz.Rect(group[0]['bbox'])
                        for span in group[1:]:box |= fitz.Rect(span['bbox'])
                        dominant = max(group,key=lambda s:len(s['text']))
                        chars = [c for c in el.metadata.get('chars', [])
                                 if box.intersects(fitz.Rect(c['bbox']))]
                        result.append(replace(el, content=content, source_content=''.join(s['text'] for s in group),
                            element_id=f'{el.element_id}_cell_{index}', bbox=tuple(box),
                            metadata={**el.metadata, 'spans':group, 'chars':chars, 'line_regions':[],
                                'source_bbox':list(box), 'layout_bbox':list(box), 'color':dominant['color'],
                                'fontsize':dominant['size'], 'flags':dominant['flags'], 'parent_id':el.element_id}))
                    continue
                if cut:
                    el = replace(el, metadata={**el.metadata, 'review_reasons':
                        list(el.metadata.get('review_reasons', [])) +
                        ['흰색 제목과 본문의 대응을 확인하세요. 번역문에서 제목: 본문 형태로 구분해 주세요.']})
            lines = el.metadata.get("line_regions", [])
            horizontal = any(
                abs(a['bbox'][1] - b['bbox'][1]) < 2 and
                (a['bbox'][2] <= b['bbox'][0] or b['bbox'][2] <= a['bbox'][0])
                for i, a in enumerate(lines) for b in lines[i + 1:])
            parts = el.content.strip().splitlines()
            # Keep text-based rules and stat rows in their own original boxes.
            # Otherwise a short translated name shrinks the long underscore rule
            # and prevents matching its name-only underline independently.
            structural = any(re.fullmatch(r'\s*[_＿]{8,}\s*', line.get('text', '')) or
                             re.fullmatch(r'(?:\s*(?:STR|CON|POW|DEX|APP|SIZ|INT|EDU|HP|MP|SAN)'
                                          r'\s*[:：=]?\s*\d+\s*)+', line.get('text', ''), re.I)
                             for line in lines)
            correspondence = len(parts) == len(lines) and all(p.strip() for p in parts)
            if structural and correspondence:
                for line, part in zip(lines, parts):
                    if re.fullmatch(r'\s*[_＿]{8,}\s*', line.get('text', '')) and part.strip() != line['text'].strip():
                        correspondence = False
            if (horizontal or structural) and correspondence:
                for i, (line, content) in enumerate(zip(lines, parts)):
                    dominant = max(line['spans'], key=lambda s: len(s['text'].strip()))
                    result.append(replace(el, content=content.strip(), source_content=line['text'],
                        bbox=tuple(line.get('layout_bbox', line['bbox'])), element_id=f'{el.element_id}_cell_{i}',
                        metadata={**el.metadata, 'chars': line['chars'], 'spans': line['spans'],
                                  'source_bbox': list(line['bbox']), 'layout_bbox': list(line.get('layout_bbox', line['bbox'])),
                                  'fontsize': dominant['size'], 'color': dominant['color'],
                                  'flags': dominant['flags'], 'parent_id': el.element_id,
                                  '_rule_prose': structural and not horizontal and any(re.fullmatch(r'\s*[_＿]{8,}\s*', x.get('text', '')) for x in lines)}))
            else:
                # Ambiguous cell correspondence must never be guessed.
                metadata = dict(el.metadata)
                if horizontal:
                    metadata['review_reasons'] = list(metadata.get('review_reasons', [])) + [
                        '좌우 셀과 번역문 줄 수가 달라 셀별 대응을 확인해야 합니다.']
                result.append(replace(el, metadata=metadata,
                    bbox=tuple(metadata.get('layout_bbox', el.bbox)) if el.bbox else None))
        # Font ascent/descent boxes can overlap although consecutive lines do not.
        # An underscore separator does not turn the prose below it into table
        # cells. Rejoin consecutive prose rows while retaining title/rule rows.
        merged = []
        for el in result:
            parent = el.metadata.get('parent_id')
            is_prose = (parent and el.metadata.get('_rule_prose') and len(el.source_content or '') >= 25
                        and not re.fullmatch(r'[\s_＿]+', el.source_content or '')
                        and not re.fullmatch(r'(?:\s*(?:STR|CON|DEX|APP|HP|MP)\s*[:：=]?\s*\d+\s*)+', el.source_content or '', re.I))
            previous = merged[-1] if merged else None
            if (is_prose and previous and previous.metadata.get('_prose_parent') == parent
                    and previous.page_num == el.page_num
                    and 0 <= el.bbox[1] - previous.bbox[1]
                    and el.bbox[1] - previous.bbox[3] <= 4
                    and abs(el.bbox[0] - previous.bbox[0]) <= 4):
                previous.bbox = tuple(fitz.Rect(previous.bbox) | fitz.Rect(el.bbox))
                previous.content += ' ' + el.content
                previous.source_content += '\n' + el.source_content
                previous.metadata['chars'] = previous.metadata.get('chars', []) + el.metadata.get('chars', [])
                previous.metadata['spans'] = previous.metadata.get('spans', []) + el.metadata.get('spans', [])
                previous.metadata['source_bbox'] = list(previous.bbox)
                previous.metadata['layout_bbox'] = list(previous.bbox)
            else:
                if is_prose:el.metadata['_prose_parent'] = parent
                merged.append(el)
        result = merged
        counters = {}
        for part in result:
            parent = part.metadata.get('parent_id')
            if parent:
                for key in tuple(part.metadata):
                    if key.startswith('paragraph_') or key in ('prose_layout','joint_paragraph_layout',
                            'source_line_count','source_lines','layout_members','member_ids','column_id'):
                        part.metadata.pop(key)
                part.metadata['part_index'] = counters.get(parent,0)
                counters[parent] = part.metadata['part_index']+1
        # Allocate the intervening boundary to the lower line before fitting new ink.
        for el in result:
            if not el.bbox or el.metadata.get('writing_mode') == 'vertical-rl':
                continue
            box = fitz.Rect(el.bbox)
            for other in result:
                if other is el or other.page_num != el.page_num or not other.bbox:
                    continue
                below = fitz.Rect(other.bbox)
                overlap = box.y1 - below.y0
                if (box.x0 < below.x1 and box.x1 > below.x0 and below.y0 > box.y0 and
                        0 < overlap <= min(box.height, below.height) * .15):
                    el.metadata.setdefault('source_bbox', list(el.bbox))
                    box.y1 = below.y0 - .2
            el.bbox = tuple(box)
        return result

    @staticmethod
    def _text_underlines(el, page, *, complete=True):
        """Only match separate strokes closely following complete text rows."""
        rows = {}
        size = float(el.metadata.get('fontsize', 12))
        for char in el.metadata.get('chars', []):
            if not char.get('c', char.get('text', '')).strip():
                continue
            box = fitz.Rect(char['bbox'])
            # Mixed Latin/Japanese fonts have different descent boxes on the
            # same printed baseline. Do not mistake these for separate lines.
            row_key = next((y for y in rows if abs(y - box.y1) <= size * .15),
                           round(box.y1, 1))
            rows.setdefault(row_key, []).append(box)
        if not rows:
            return []
        matches = []
        for boxes in rows.values():
            row = fitz.Rect(boxes[0])
            for box in boxes[1:]: row |= box
            found = []
            for d in page.get_drawings():
                if d['type'] != 's' or len(d['items']) != 1 or d['items'][0][0] != 'l':
                    continue
                r = fitz.Rect(d['rect'])
                if (r.height < .1 and 0 < d['width'] <= 1.5
                        and abs(r.y0-row.y1) <= size*.2
                        and ((abs(r.x0-row.x0) <= size*.6 and abs(r.x1-row.x1) <= size*.6)
                             or (not complete and r.x0 >= row.x0-size*.2
                                 and r.x1 <= row.x1+size*.2 and r.width > 1))):
                    found.append(d)
            if len(found) != 1:
                if complete:
                    return []  # Partial emphasis needs a semantic mapping, not a guess.
                continue
            matches.extend(found)
        return matches

    @staticmethod
    def _mapped_underlines(el, page):
        """Map only full rows, invariant tokens, or explicit ellipsis-separated tails."""
        size = float(el.metadata.get('fontsize', 12))
        chars = el.metadata.get('chars', [])
        target = ''.join(el.content.split())
        plans = []
        for drawing in page.get_drawings():
            if len(drawing['items']) != 1:
                continue
            box = fitz.Rect(drawing['rect'])
            stroke = drawing['type'] == 's' and drawing['items'][0][0] == 'l' and box.height < .1 and 0 < (drawing.get('width') or 0) <= 1.5
            filled = drawing['type'] == 'f' and drawing['items'][0][0] == 're' and 0 < box.height <= min(1.5, size*.12) and box.width > size
            if not (stroke or filled):
                continue
            row = [c for c in chars if c.get('c', c.get('text','')).strip() and abs(fitz.Rect(c['bbox']).y1-box.y0) <= size*.25]
            if not row:
                continue
            row.sort(key=lambda c:c['bbox'][0])
            if box.x0 < row[0]['bbox'][0]-size*.6 or box.x1 > row[-1]['bbox'][2]+size*.6:
                continue  # Long rules must remain original artwork.
            marked = [c for c in row if box.x0-.5 <= (c['bbox'][0]+c['bbox'][2])/2 <= box.x1+.5]
            if not marked:
                continue
            source_row = ''.join(c.get('c',c.get('text','')) for c in row)
            phrase = ''.join(c.get('c',c.get('text','')) for c in marked)
            mapped = None
            if len(marked) == len(row) and ''.join((el.source_content or '').split()) == source_row:
                mapped = target
            elif re.fullmatch(r'[0-9A-Za-z+−/().]+', phrase) and target.count(phrase) == 1:
                mapped = phrase
            elif marked[-1] is row[-1]:
                source_parts = re.split(r'[…⋯]+|[.]{3,}', source_row)
                target_parts = re.split(r'[…⋯]+|[.]{3,}', target)
                if len(source_parts) == len(target_parts) == 2 and source_parts[1] == phrase:
                    mapped = target_parts[1]
            if not mapped or target.count(mapped) != 1:
                continue
            plans.append({**drawing, 'width': box.height if filled else drawing['width'],
                          'color': drawing['fill'] if filled else drawing['color'],
                          'stroke_opacity': drawing.get('fill_opacity', 1) if filled else drawing.get('stroke_opacity', 1),
                          'target_range': (target.index(mapped), target.index(mapped)+len(mapped))})
        return plans

    @staticmethod
    def _draw_translated_underlines(page, rect, body, css, archive, scale_low, style):
        # Measure the actual wrapped/scaled HTML, rather than the source lines.
        with fitz.open() as probe:
            trial = probe.new_page(width=rect.width, height=rect.height)
            spare, scale = trial.insert_htmlbox(trial.rect, body, css=css,
                                               archive=archive, scale_low=scale_low)
            if spare < 0:
                raise ValueError('밑줄 배치를 위한 번역문 측정에 실패했습니다.')
            offset = 0
            for block in trial.get_text('rawdict')['blocks']:
                for line in block.get('lines', []):
                    chars = [c for s in line['spans'] for c in s['chars'] if c['c'].strip()]
                    if not chars: continue
                    start, end = style.get('target_range', (0, 10**9))
                    selected = [c for i,c in enumerate(chars, offset) if start <= i < end]
                    offset += len(chars)
                    if not selected: continue
                    chars = selected
                    spans = line['spans']
                    y = max(s['origin'][1] + s['size']*.12 for s in spans)
                    y = min(y, rect.height - style['width']/2)
                    page.draw_line((rect.x0+min(c['bbox'][0] for c in chars), rect.y0+y),
                                   (rect.x0+max(c['bbox'][2] for c in chars), rect.y0+y),
                                   color=style['color'], width=style['width']*scale,
                                   stroke_opacity=style['stroke_opacity'], overlay=True)

    @staticmethod
    def _table_cell_rect(el, page, elements):
        """Recognize repeated shaded label rows with matching full-width rules."""
        box = fitz.Rect(el.metadata.get('layout_bbox', el.bbox))
        drawings = page.get_drawings()
        labels = [fitz.Rect(d['items'][0][1]) for d in drawings
                  if d.get('fill') is not None and d.get('fill_opacity', 1) == 1
                  and len(d.get('items', [])) == 1 and d['items'][0][0] == 're'
                  and 12 <= fitz.Rect(d['rect']).height <= 80]
        rules = [fitz.Rect(d['rect']) for d in drawings
                 if d.get('fill') is None and fitz.Rect(d['rect']).height < .5
                 and fitz.Rect(d['rect']).width > 100]
        candidates = []
        # Open-sided tables: repeated horizontal rules plus an actual internal divider.
        verticals = [fitz.Rect(d['rect']) for d in drawings
                     if d.get('fill') is None and fitz.Rect(d['rect']).width < .5
                     and fitz.Rect(d['rect']).height > 20]
        for upper in rules:
            if upper.y0 > box.y0:continue
            matching = sorted([r for r in rules if abs(r.x0-upper.x0)<1
                               and abs(r.x1-upper.x1)<1], key=lambda r:r.y0)
            if len(matching)<3:continue
            lower = next((r for r in matching if r.y0>upper.y0+1),None)
            if lower is None or lower.y0 < box.y1 or lower.y0-upper.y0 > 100:continue
            dividers = [r.x0 for r in verticals if upper.x0 < r.x0 < upper.x1
                        and r.y0 <= upper.y0+1 and r.y1 >= lower.y0-1]
            if not dividers:continue
            edges = sorted(set([upper.x0,upper.x1,*dividers]))
            for left,right in zip(edges,edges[1:]):
                cell=fitz.Rect(left,upper.y0,right,lower.y0)
                if cell.contains(box):candidates.append(cell)
        for label in labels:
            siblings = [r for r in labels if abs(r.x0-label.x0)<1 and abs(r.x1-label.x1)<1]
            if len(siblings) < 3 or not (label.y0 <= box.y0 and box.y1 <= label.y1):continue
            edges = [r for r in rules if abs(r.x0-label.x0)<1 and r.x1 > label.x1+20]
            top = [r for r in edges if abs(r.y0-label.y0)<1]
            bottom = [r for r in edges if abs(r.y0-label.y1)<1]
            if not top or not bottom:continue
            right = min(top[0].x1, bottom[0].x1)
            cell = (fitz.Rect(label) if box.x1 <= label.x1 else
                    fitz.Rect(label.x1,label.y0,right,label.y1) if box.x0 >= label.x1 else None)
            if cell is not None and cell.contains(box):candidates.append(cell)
        for cell in sorted(candidates,key=lambda r:r.get_area()):
            if any(fitz.Rect(d['rect']).intersects(cell)
                   and not (fitz.Rect(d['rect']) + (-1,-1,1,1)).contains(cell)
                   and not (box + (-1,-1,1,1)).contains(fitz.Rect(d['rect']))
                   and fitz.Rect(d['rect']).width > 1 and fitz.Rect(d['rect']).height > 1
                   for d in drawings):continue
            if any(other.element_id != el.element_id and other.page_num == el.page_num and other.bbox
                   and fitz.Rect(other.bbox).intersects(cell)
                   for other in elements):continue
            if any(fitz.Rect(link['from']).intersects(cell) for link in page.get_links()):continue
            if any(fitz.Rect(a.rect).intersects(cell) for a in page.annots() or []):continue
            if any(fitz.Rect(w.rect).intersects(cell) for w in page.widgets() or []):continue
            return fitz.Rect(cell.x0+6,cell.y0+2,cell.x1-6,cell.y1-2)
        return None

    @staticmethod
    def _edited_rect(el):
        return fitz.Rect(el.bbox) | fitz.Rect(el.metadata.get('source_bbox', el.bbox))

    @staticmethod
    def _visual_edit_regions(el):
        """Include bounded glyph overhangs, not an expanded page-wide text panel."""
        regions = [SpatialExporter._edited_rect(el)]
        for char in el.metadata.get('chars', []):
            if not char.get('c', char.get('char', '')).strip():
                continue
            rect = fitz.Rect(char['bbox'])
            if rect.is_empty or rect.is_infinite:
                continue
            # Embedded font metrics can under-report e.g. the tail of Q.
            # _outside_difference adds 2pt; permit at most another 2.5pt,
            # locally around the original glyph, never the whole panel.
            extra = max(0, min(4.5, rect.height * .16) - 2)
            regions.append(fitz.Rect(rect.x0-extra, rect.y0-extra,
                                     rect.x1+extra, rect.y1+extra))
        return regions

    @staticmethod
    def _image_label_space(el, page, elements):
        """Grow only through raster-confirmed white space, never across map ink."""
        original = fitz.Rect(el.bbox)
        bounds = page.rect * page.derotation_matrix
        limit = fitz.Rect(original.x0 - 36, original.y0 - 8,
                          original.x1 + 36, original.y1 + 8) & bounds
        rotation = page.rotation
        try:
            page.set_rotation(0)
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=limit,
                                  colorspace=fitz.csRGB, alpha=False)
        finally:
            page.set_rotation(rotation)
        samples = pix.samples
        peers = [fitz.Rect(e.bbox) for e in elements if e is not el
                 and e.page_num == el.page_num and e.bbox
                 and e.element_type != ElementType.IMAGE]
        def clear(strip):
            if any(strip.intersects(r) for r in peers):
                return False
            pixels = (strip * fitz.Matrix(2, 2)).irect
            for y in range(max(0, pixels.y0-pix.y), min(pix.height, pixels.y1-pix.y)):
                for x in range(max(0, pixels.x0-pix.x), min(pix.width, pixels.x1-pix.x)):
                    offset = y * pix.stride + x * pix.n
                    if min(samples[offset:offset+3]) < 245:
                        return False
            return True
        box = fitz.Rect(original)
        for side in (0, 2, 1, 3):
            for _ in range(36 if side in (0, 2) else 8):
                candidate = fitz.Rect(box)
                candidate[side] += -1 if side in (0, 1) else 1
                if not limit.contains(candidate):
                    break
                strip = (fitz.Rect(candidate.x0, candidate.y0, box.x0, candidate.y1) if side == 0 else
                         fitz.Rect(box.x1, candidate.y0, candidate.x1, candidate.y1) if side == 2 else
                         fitz.Rect(candidate.x0, candidate.y0, candidate.x1, box.y0) if side == 1 else
                         fitz.Rect(candidate.x0, box.y1, candidate.x1, candidate.y1))
                if not clear(strip):
                    break
                box = candidate
        return box

    @staticmethod
    def _available_rect(el, page, elements, images, *, grow_width=True, grow_up=False, flexible_width=False):
        """Use free space bounded by the column, panel, and current page objects."""
        original = fitz.Rect(el.bbox)
        if el.metadata.get('image_overlay'):return original
        bounds = page.rect * page.derotation_matrix
        right = original.x1
        left = original.x0
        flexible_width = flexible_width and grow_width and not el.metadata.get('separate_cell')
        if grow_width and not el.metadata.get('separate_cell'):
            size = float(el.metadata.get('fontsize', 12))
            anchors = [fitz.Rect(e.metadata.get('layout_bbox', e.bbox)) for e in elements
                       if e is not el and e.page_num == el.page_num and e.bbox
                       and not e.metadata.get('separate_cell')
                       and abs(e.bbox[0] - original.x0) <= 1
                       and (0 <= e.bbox[1] - original.y1 <= size * 3
                            or 0 <= original.y0 - e.bbox[3] <= size * 3)
                       and e.bbox[3] - e.bbox[1] > size * 2]
            if anchors:
                right = max(original.x1, min(r.x1 for r in anchors))
            elif (original.height <= size * 1.8 and
                  re.match(r'^\s*[・•●]\s*', el.source_content or el.content)):
                # A short list label can use the width shared by nearby list
                # siblings. Two matching rows establish a bound; a lone label
                # or unrelated heading cannot authorize page-wide growth.
                siblings = [fitz.Rect(e.metadata.get('layout_bbox', e.bbox)) for e in elements
                    if e is not el and e.page_num == el.page_num and e.bbox
                    and not e.metadata.get('separate_cell')
                    and abs(e.bbox[0] - original.x0) <= 1
                    and e.bbox[3] - e.bbox[1] <= size * 1.8
                    and 0 < abs(e.bbox[1] - original.y0) <= size * 4
                    and re.match(r'^\s*[・•●]\s*', e.source_content or e.content)]
                if len(siblings) >= 2:
                    right = max(original.x1, min(r.x1 for r in siblings))
        if flexible_width:
            panels = [fitz.Rect(d['rect']) for d in page.get_drawings()
                      if d.get('fill') is not None and d.get('fill_opacity', 1) == 1
                      and len(d.get('items', [])) == 1 and d['items'][0][0] == 're'
                      and fitz.Rect(d['rect']).contains(original)
                      and fitz.Rect(d['rect']).get_area() < bounds.get_area() * .8]
            enclosing_panel = min(panels, key=lambda r: r.get_area()) if panels else None
            left, right = min(original.x0, bounds.x0 + 12), max(original.x1, bounds.x1 - 12)
            # Preserve gutters even when a neighboring column has no text at this height.
            for other in elements:
                if other is el or other.page_num != el.page_num or not other.bbox:
                    continue
                r = fitz.Rect(other.metadata.get('layout_bbox', other.bbox))
                # A self-contained title panel is not part of a distant table/footer column.
                # Real objects at the panel's height still constrain growth below.
                if enclosing_panel and (r.y1 <= enclosing_panel.y0 or r.y0 >= enclosing_panel.y1):
                    continue
                if r.x1 <= original.x0:
                    left = max(left, (r.x1 + original.x0) / 2)
                elif r.x0 >= original.x1:
                    right = min(right, (original.x1 + r.x0) / 2)
        right = min(right, bounds.x1 - 12)
        bottom = max(original.y1, bounds.y1 - 12)
        drawings = page.get_drawings()
        cells = [fitz.Rect(item[1]) for d in drawings
                 if d.get('fill') is not None and d.get('fill_opacity') == 1
                 for item in d['items'] if item[0] == 're'
                 and fitz.Rect(item[1]).get_area() < bounds.get_area() * .8
                 and fitz.Rect(item[1]).contains(original)]
        cell = min(cells, key=lambda r: r.get_area()) if cells else None
        if cell:
            right, bottom = min(right, cell.x1 - .25), min(bottom, cell.y1 - .25)
            left = max(left, min(original.x0, cell.x0 + .25))
        # Rounded opaque panels also provide background behind text. Keep their
        # boundary and all intervening text/rules as obstacles to expansion.
        panel = any(d.get('fill') is not None and d.get('fill_opacity') == 1 and
                    fitz.Rect(d['rect']).contains(original) for d in drawings)
        clearance = .25 if cell else 2
        obstacles = [fitz.Rect(e.bbox) for e in elements
                     if e is not el and e.page_num == el.page_num and e.bbox]
        for image in images:
            if image.page_num != el.page_num or not image.bbox or image.element_id in el.metadata.get("image_member_ids", []):
                continue
            image_rect = fitz.Rect(image.bbox)
            if image_rect.contains(original) and (image.metadata.get('subrole') == 'background' or panel):
                right, bottom = min(right, image_rect.x1), min(bottom, image_rect.y1)
                left = max(left, min(original.x0, image_rect.x0))
            else:
                obstacles.extend(protected_rects(image))
        obstacles += [fitz.Rect(link['from']) * page.derotation_matrix for link in page.get_links()]
        obstacles += [fitz.Rect(a.rect) for a in page.annots() or []]
        obstacles += [fitz.Rect(w.rect) for w in page.widgets() or []]
        for drawing in drawings:
            r = fitz.Rect(drawing['rect'])
            # A containing background is already behind the original text. Its edges
            # still bound growth; small rules need padding because they have zero area.
            # Source highlight rectangles can stop slightly before the last
            # glyph's extraction box. They still bound the row's free height.
            row_background = (drawing.get('fill') is not None and drawing.get('fill_opacity', 1) == 1
                and len(drawing.get('items', [])) == 1 and drawing['items'][0][0] == 're'
                and r.y0 <= original.y0 and r.y1 >= original.y1
                and r.x0 <= original.x0 + 1
                and 0 <= original.x1 - r.x1 <= float(el.metadata.get('fontsize', 12)) * .5)
            if (r + (-1, -1, 1, 1)).contains(original) or row_background:
                right, bottom = min(right, r.x1 - 1), min(bottom, r.y1 - 1)
                left = max(left, min(original.x0, r.x0 + 1))
            else:
                obstacles.append(r + (-.5, -.5, .5, .5))
        for r in obstacles:
            if r.intersects(original):
                if r.x0 < original.x0:
                    left = max(left, original.x0)
                if r.x1 > original.x1:
                    right = min(right, original.x1)
                # Do not grow further into an existing background image.
                if r.contains(original):
                    right, bottom = min(right, original.x1), min(bottom, original.y1)
                continue
            if r.y0 < original.y1 and r.y1 > original.y0 and r.x0 >= original.x1:
                right = min(right, r.x0 - clearance)
            if r.y0 < original.y1 and r.y1 > original.y0 and r.x1 <= original.x0:
                left = max(left, r.x1 + clearance)
        left = min(original.x0, left)
        right = max(original.x1, right)
        # A background alone never establishes a column. Horizontal growth
        # requires the aligned neighboring paragraph evidence above.
        if not flexible_width:left = original.x0
        if not grow_width:right = original.x1
        for r in obstacles:
            if r.x0 < right and r.x1 > left and r.y0 >= original.y1:
                bottom = min(bottom, r.y0 - clearance)
            elif r.x0 < right and r.x1 > left and r.y0 < original.y1 < r.y1:
                bottom = min(bottom, original.y1)
        top = original.y0
        if grow_up and not el.metadata.get('separate_cell'):
            top = min(original.y0, bounds.y0 + 12)
            # A containing panel/image is a boundary, not permission to leave it.
            containers = [fitz.Rect(d['rect']) for d in drawings
                          if (fitz.Rect(d['rect']) + (-1, -1, 1, 1)).contains(original)]
            containers += [fitz.Rect(i.bbox) for i in images
                           if i.page_num == el.page_num and i.bbox and fitz.Rect(i.bbox).contains(original)]
            for boundary in containers:top = max(top, min(original.y0, boundary.y0 + 1))
            for obstacle in obstacles:
                if obstacle.x0 < right and obstacle.x1 > left:
                    if obstacle.y1 <= original.y0:
                        top = max(top, min(original.y0, obstacle.y1 + clearance))
                    elif obstacle.y0 < original.y0 < obstacle.y1:
                        top = original.y0
        return fitz.Rect(left, top, right, max(original.y1, bottom))

    @staticmethod
    def _panel_space(el, page, elements, images):
        """Use the interior of an evidenced centered panel, never across columns."""
        original = fitz.Rect(el.bbox)
        panels = [fitz.Rect(d['rect']) for d in page.get_drawings()
                  if d.get('fill') is not None and d.get('fill_opacity', 1) == 1
                  and fitz.Rect(d['rect']).contains(original)
                  and fitz.Rect(d['rect']).get_area() < page.rect.get_area() * .8
                  and abs((d['rect'].x0 + d['rect'].x1 - original.x0 - original.x1) / 2) <= 4]
        if not panels or el.metadata.get('separate_cell'):return original
        panel = min(panels, key=lambda r:r.get_area())
        candidate = fitz.Rect(panel.x0 + 6, original.y0, panel.x1 - 6, original.y1)
        obstacles = [r for e in [*elements, *images]
                     if e is not el and e.page_num == el.page_num and e.bbox
                     and not (e.element_type == ElementType.IMAGE and e.metadata.get('subrole') == 'background')
                     for r in (protected_rects(e) if e.element_type == ElementType.IMAGE else [fitz.Rect(e.bbox)])]
        obstacles += [fitz.Rect(a.rect) for a in page.annots() or []]
        obstacles += [fitz.Rect(a.rect) for a in page.widgets() or []]
        obstacles += [fitz.Rect(l['from']) * page.derotation_matrix for l in page.get_links()]
        obstacles += [fitz.Rect(d['rect']) + (-.5,-.5,.5,.5) for d in page.get_drawings()
                      if not fitz.Rect(d['rect']).contains(original)]
        for r in obstacles:
            if r.y0 < candidate.y1 and r.y1 > candidate.y0:
                if r.x1 <= original.x0:candidate.x0 = max(candidate.x0, r.x1 + 2)
                elif r.x0 >= original.x1:candidate.x1 = min(candidate.x1, r.x0 - 2)
                elif r.intersects(candidate):return original
        # Symmetric expansion retains the source center.
        center = (original.x0 + original.x1) / 2
        half = min(center-candidate.x0, candidate.x1-center)
        if half <= original.width / 2:return original
        return fitz.Rect(center-half, original.y0, center+half, original.y1)

    @staticmethod
    def _single_line_space(el, page, elements, images, *, short_label=False):
        """Use evidenced column/row whitespace, never a page-wide guessed box."""
        box = fitz.Rect(el.bbox)
        if el.metadata.get('image_overlay'):return box
        lines = el.metadata.get('line_regions', [])
        size = float(el.metadata.get('fontsize', 12))
        # Paragraph reconstruction clears line_regions; height still separates
        # one-line ink boxes from multiline paragraphs (including ruby titles).
        heading = short_label and size >= 14 and len(lines) <= 3 and len(el.content.strip()) <= 40
        if ((len(lines) > 1 or box.height > size * 1.8) and not heading or
                el.metadata.get('writing_mode') == 'vertical-rl'):
            return box
        peers = [e for e in elements if e is not el and e.page_num == el.page_num and e.bbox]
        candidate = fitz.Rect(box)
        row = [e for e in peers if abs(fitz.Rect(e.metadata.get('layout_bbox', e.bbox)).y0 - box.y0) < 2]
        if el.metadata.get('separate_cell') and row:
            # Share only the gap between source ink boxes. Every cell computes
            # the same boundary, irrespective of fitting order or translation.
            originals = [fitz.Rect(e.metadata.get('layout_bbox', e.bbox)) for e in row]
            left = [r.x1 for r in originals if r.x1 <= box.x0]
            right = [r.x0 for r in originals if r.x0 >= box.x1]
            if left:
                candidate.x0 = (max(left) + box.x0) / 2 + .3
            if right:
                candidate.x1 = (min(right) + box.x1) / 2 - .3
        else:
            # A nearby paragraph with the same left edge is evidence of this
            # column's width. Do not infer a column from a distant/full-page box.
            anchors = [fitz.Rect(e.metadata.get('layout_bbox', e.bbox)) for e in peers
                       if (len(e.metadata.get('line_regions', [])) > 1 or
                           fitz.Rect(e.bbox).height > float(e.metadata.get('fontsize', 12)) * 2)
                       and 0 <= fitz.Rect(e.bbox).x0 - box.x0 <= size
                       and 0 <= fitz.Rect(e.bbox).y0 - box.y1 <= size * 3]
            if anchors:
                anchor = min(anchors, key=lambda r: r.y0)
                candidate.x1 = max(box.x1, anchor.x1)
            elif short_label and len(el.content.strip()) <= 40:
                # Small labels may use only a bounded adjacent gap, not an
                # inferred page-wide column. All objects still constrain it below.
                candidate.x1 = min(box.x1 + size * 2, (page.rect * page.derotation_matrix).x1 - 12)
            # A heading above a compact statistics row may have no paragraph
            # below it. Follow that row only while inter-cell gaps stay small.
            starts = [e for e in peers if e.metadata.get('separate_cell')
                      and abs(fitz.Rect(e.bbox).x0 - box.x0) < 1
                      and 0 <= fitz.Rect(e.bbox).y0 - box.y1 <= size]
            if starts:
                start = min(starts, key=lambda e: e.bbox[1])
                end = start.bbox[2]
                for e in sorted(peers, key=lambda e: e.bbox[0]):
                    r = fitz.Rect(e.metadata.get('layout_bbox', e.bbox))
                    if (e.metadata.get('separate_cell') and abs(r.y0 - start.bbox[1]) < 2
                            and r.x0 >= start.bbox[0] and 0 <= r.x0 - end <= size * 2.5):
                        end = max(end, r.x1)
                candidate.x1 = max(candidate.x1, end)
        # Keep the bottom edge fixed. Only a verified table band's top padding
        # may be used; bound lateral growth against all other content.
        obstacles = [fitz.Rect(e.bbox) for e in peers]
        obstacles += [fitz.Rect(e.bbox) for e in images if e.page_num == el.page_num and e.bbox
                      and e.metadata.get('subrole') != 'background']
        obstacles += [fitz.Rect(link['from']) * page.derotation_matrix for link in page.get_links()]
        obstacles += [fitz.Rect(a.rect) for a in page.annots() or []]
        obstacles += [fitz.Rect(w.rect) for w in page.widgets() or []]
        drawings = page.get_drawings()
        if el.metadata.get('separate_cell'):
            cells = [fitz.Rect(item[1]) for d in drawings if d.get('fill') is not None
                     for item in d['items'] if item[0] == 're'
                     and fitz.Rect(item[1]).contains(box)
                     and box.height <= fitz.Rect(item[1]).height <= size * 2]
            if cells:
                cell = min(cells, key=lambda r: r.get_area())
                candidate.x0 = max(candidate.x0, cell.x0 + .25)
                candidate.x1 = min(candidate.x1, cell.x1 - .25)
                candidate.y0 = min(box.y0, cell.y0 + .25)
        for drawing in drawings:
            r = fitz.Rect(drawing['rect'])
            if r.contains(box):
                candidate.x0 = max(candidate.x0, min(box.x0, r.x0 + .5))
                candidate.x1 = min(candidate.x1, max(box.x1, r.x1 - .5))
                # A short filled row is an actual table band, unlike a large
                # decorative panel. Its top padding is usable by Korean glyphs.
                if (el.metadata.get('separate_cell') and drawing.get('fill') is not None
                        and box.height <= r.height <= size * 2):
                    candidate.y0 = min(candidate.y0, r.y0 + .25)
            else:
                obstacles.append(r + (-.5, -.5, .5, .5))
        for r in obstacles:
            if r.y0 >= candidate.y1 or r.y1 <= candidate.y0:
                continue
            if r.x0 >= box.x1:
                candidate.x1 = min(candidate.x1, max(box.x1, r.x0 - .5))
            elif r.x1 <= box.x0:
                candidate.x0 = max(candidate.x0, min(box.x0, r.x1 + .5))
            elif r.intersects(candidate) and not r.contains(candidate):
                return box
        return candidate

    @staticmethod
    def _page_obstacle_issues(page, entries, images):
        """Validate final placements together against original page obstacles."""
        issues = []
        drawings = page.get_drawings()
        fixed = [fitz.Rect(a.rect) for a in page.annots() or []]
        fixed += [fitz.Rect(w.rect) for w in page.widgets() or []]
        for el, *_ in entries:
            rect = fitz.Rect(el.bbox)
            source = fitz.Rect(el.metadata.get('source_bbox', el.bbox))
            if not (page.rect * page.derotation_matrix).contains(rect):
                issues.append(SpatialExporter._issue(el, 'bbox',
                    '최종 배치가 페이지 경계를 벗어납니다.'))
            for image in images:
                if image.page_num != el.page_num or not image.bbox or image.element_id in el.metadata.get("image_member_ids", []):
                    continue
                obstacle = fitz.Rect(image.bbox)
                # Preserve existing text-over-image arrangements, but do not
                # introduce new overlap or expand outside that background.
                allowed = obstacle.contains(source) and obstacle.contains(rect)
                if any(r.intersects(rect) for r in protected_rects(image)) and not allowed:
                    issues.append(SpatialExporter._issue(el, 'illustration_overlap',
                        '최종 배치가 이미지 보호 영역을 침범합니다.'))
                    break
            if any(r.intersects(rect) and not r.intersects(source) for r in fixed):
                issues.append(SpatialExporter._issue(el, 'translation_overlap',
                    '최종 배치가 주석·입력 필드 영역을 침범합니다.'))
            for drawing in drawings:
                r = fitz.Rect(drawing['rect'])
                if r.contains(source) and drawing.get('fill') is not None:
                    if not (r + (-1, -1, 1, 1)).contains(rect):
                        issues.append(SpatialExporter._issue(el, 'translation_overlap',
                            '최종 배치가 원본 설명 상자의 경계를 벗어납니다.'))
                        break
                # New crossings of separator rules are forbidden. Existing
                # underlines/highlights are handled by their dedicated mapper.
                if min(r.width, r.height) <= 1 and max(r.width, r.height) > 5:
                    obstacle = r + (-.25, -.25, .25, .25)
                    if obstacle.intersects(rect) and not obstacle.intersects(source):
                        issues.append(SpatialExporter._issue(el, 'translation_overlap',
                            '최종 배치가 원본 구분선을 침범합니다.'))
                        break
        return issues

    @staticmethod
    def _issue(el, code, reason):
        return {"page": el.page_num + 1, "element_id": el.element_id,
                "bbox": list(el.bbox) if el.bbox else None, "code": code, "reason": reason}

    @staticmethod
    def _redaction_boxes(el):
        if el.metadata.get('writing_mode') == 'vertical-rl':
            # Vertical PDF glyph origins do not reliably intersect horizontal
            # mid-glyph strips. The parser checks this entire panel for other text.
            return [fitz.Rect(el.metadata.get('source_bbox', el.bbox))]
        # A thin band through each glyph removes that glyph without unnecessarily
        # touching ascenders/descenders in adjacent lines. Never paint white.
        boxes = []
        for char in el.metadata.get("chars", []):
            rect = fitz.Rect(char["bbox"])
            if not rect.is_empty and not rect.is_infinite:
                boxes.append(fitz.Rect(rect.x0 + rect.width * .1, rect.y0 + rect.height * .4,
                                       rect.x1 - rect.width * .1, rect.y1 - rect.height * .4))
        return boxes

    @staticmethod
    def _outside_difference(before, after, regions):
        """Pixel equality outside edited regions, with a 2pt antialias margin."""
        if (before.width, before.height, before.n) != (after.width, after.height, after.n):
            return -1
        a, b = before.samples, after.samples
        channels, width = before.n, before.width
        boxes = [fitz.Rect(r.x0 - 2, r.y0 - 2, r.x1 + 2, r.y1 + 2).irect for r in regions]
        changed = 0
        for y in range(before.height):
            intervals = sorted((max(0, r.x0), min(width, r.x1)) for r in boxes
                               if r.y0 <= y < r.y1)
            cursor = 0
            for left, right in intervals + [(width, width)]:
                if left > cursor:
                    start = (y * width + cursor) * channels
                    end = (y * width + left) * channels
                    changed += sum(x != z for x, z in zip(a[start:end], b[start:end]))
                cursor = max(cursor, right)
        return changed

    def _fit_prose(self, el, page, neighbors, images, body, css, archive, digest, low, cancel):
        """Reserve in reading order. Earlier reservations and later original ink are obstacles."""
        original = fitz.Rect(el.bbox)
        size = el.metadata['fontsize']
        preferred = min(size,max(9,size*.9)) if size>=9 else size*.9
        goal = max(low,preferred/size)
        best = None
        seen = set()

        def measure(rect, leading):
            nonlocal best
            key = (tuple(rect),leading)
            if key in seen:
                return
            seen.add(key)
            if cancel:
                cancel()
            style = css + f'div {{line-height:{leading};}}'
            spare, scale = self._probe_fit(rect,body,style,archive,low,digest)
            if spare<0 or scale<low-.00001:
                return
            if rect != original and spare>0:
                # Consume only the necessary part of the gap above, then below.
                trim = fitz.Rect(rect)
                trim.y0 = min(original.y0, trim.y0+max(0,spare-.2))
                trim.y1 = max(original.y1, trim.y1-max(0,spare-.2-(trim.y0-rect.y0)))
                check, factor = self._probe_fit(trim,body,style,archive,low,digest)
                if check>=0 and factor>=scale:
                    rect, spare, scale = trim,check,factor
            rank = (scale>=goal-.00001,leading>=1.1,scale,-rect.get_area(),leading)
            if not best or rank>best[0]:
                best = rank,rect,style,leading,spare,scale

        measure(original,1.2)
        if not best or not best[0][0]:
            candidates = [original]
            for width,up in ((False,False),(False,True),(True,True)):
                r = self._available_rect(el,page,neighbors,images,grow_width=width,grow_up=up,
                                         flexible_width=width)
                if width:
                    # Do not infer free columns from an empty half of the page.
                    bound = el.metadata.get('_width',original.width)
                    for drawing in page.get_drawings():
                        panel = fitz.Rect(drawing['rect'])
                        if (panel.contains(original) and panel.get_area()<page.rect.get_area()*.8 and
                                any(item[0]=='re' for item in drawing['items'])):
                            bound = max(bound, panel.x1-original.x0-1)
                            break
                    # Keep an established column margin, even if the sheet itself is wider.
                    r.x0 = max(r.x0,el.metadata.get('_column_left',original.x0-size))
                    r.x1 = min(r.x1,max(original.x1,original.x0+bound))
                if r.contains(original):
                    candidates.append(r)
            for leading in (1.2,1.1,1.0):
                for rect in candidates:
                    measure(rect,leading)
                if best and best[0][0] and (best[5]==1 or leading==1.1):
                    break
        if not best:
            return None
        _,rect,style,leading,spare,scale = best
        details = dict(original_fontsize=size,preferred_floor=preferred,minimum_fontsize=size*low,
                       effective_floor=size*goal,preferred_met=scale>=goal-.00001,
                       original_layout_bbox=list(original),expanded=rect.get_area()>original.get_area()+.01)
        return rect,style,leading,spare,scale,details

    def _balance_prose(self, entries, regions, archive, digest, obstacles, cancel):
        by_id = {entry[0].element_id:i for i,entry in enumerate(entries)}
        rows = {r['element_id']:r for r in regions if 'preferred_met' in r}
        groups = []
        for el, *_ in sorted(entries, key=lambda entry: (
                entry[0].metadata.get('column_id') or '', entry[0].bbox[1])):
            row = rows.get(el.element_id)
            if not row or not row['preferred_met'] or not row.get('column_id'):
                continue
            if groups:
                prev = groups[-1][-1]
                gap = fitz.Rect(prev.bbox) | fitz.Rect(el.bbox)
                gap.y0, gap.y1 = prev.bbox[3], el.bbox[1]
                if (el.metadata.get('_flow') == prev.metadata.get('_flow') and
                        el.metadata.get('column_id') == prev.metadata.get('column_id') and
                        gap.y1>=gap.y0 and not any(gap.intersects(r) for r in obstacles)):
                    groups[-1].append(el)
                    continue
            groups.append([el])
        for group in groups:
            cap = min(rows[e.element_id]['fontsize'] for e in group)+.5
            for e in group:
                row = rows[e.element_id]
                if row['fontsize'] <= cap or cap < row['effective_floor']:
                    continue
                if cancel:
                    cancel()
                i = by_id[e.element_id]
                _,body,css,_ = entries[i]
                style = css+f'div {{font-size:{cap}pt;}}'
                if self._probe_fit(fitz.Rect(e.bbox),body,style,archive,1,digest)[0]>=0:
                    entries[i] = (e,body,style,1)
                    row.update(fontsize=cap,scale=cap/row['original_fontsize'],balanced=True)

    def export_from_spatial_elements(self, elements, output_path, base_dir=".", *,
                                    source_pdf=None, report_path=None, review_issues=None,
                                    cancel_check=None, preflight_only=False, progress_callback=None):
        import html
        import unicodedata

        if not source_pdf:
            raise ValueError("원본 PDF 경로가 필요합니다. 빈 페이지 재구성은 지원하지 않습니다.")
        from src.work_isolation import require_local
        require_local(output_path)
        output = Path(output_path).resolve()
        if output == Path(source_pdf).resolve():
            raise ValueError("원본 PDF를 덮어쓸 수 없습니다. 다른 출력 경로를 사용하세요.")
        output.parent.mkdir(parents=True, exist_ok=True)
        report_path = report_path or str(output.with_suffix(".review.json"))
        report = {"status": "checking", "source": str(Path(source_pdf).resolve()),
                  "output": str(output), "issues": list(review_issues or []), "regions": [], "pages": []}
        temporary_pdf = None
        self.last_report = None
        self.output_warnings = []
        def notify(stage, current, total):
            if cancel_check and stage != '저장·검증 완료':
                cancel_check()
            if progress_callback:
                progress_callback({'stage': stage, 'current': current, 'total': total})
        try:
            with fitz.open(source_pdf) as original, fitz.open(source_pdf) as doc, \
                    tempfile.TemporaryDirectory(prefix="trpg-font-") as font_dir:
                if doc.needs_pass:
                    raise ValueError("암호화된 PDF는 지원하지 않습니다.")
                if doc.get_ocgs():
                    report["issues"].append({"page": None, "code": "optional_content",
                        "reason": "OCG 레이어 소속 및 표시 상태 보존을 수동 검토해야 합니다."})
                font = fitz.Font(fontfile=self.font_path) if self.font_path else fitz.Font("korea")
                import hashlib
                font_digest = hashlib.sha256(font.buffer).hexdigest()
                font_file = Path(font_dir) / "translation.ttf"
                font_file.write_bytes(font.buffer)
                archive = fitz.Archive(font_dir)
                grouped = {}
                vertical_plans = {}
                underline_plans = {}
                underline_edit_boxes = {}
                # Rendering-only, value-preserving fallback; user edits stay byte-for-byte intact.
                if not font.has_glyph(ord('−')) and font.has_glyph(ord('-')):
                    elements = [replace(e, content=e.content.replace('−', '-'))
                                if e.element_type != ElementType.IMAGE and '−' in e.content
                                and e.source_content != e.content and not e.metadata.get('language_preserved') else e for e in elements]
                    report.setdefault('font_substitutions', []).append({'from':'−','to':'-',
                        'reason':'선택 글꼴의 수학 마이너스 미지원 · 출력 표기 대체'})
                text_elements = self._layout_elements(elements)
                review_only=[]
                for e in text_elements:
                    if (e.metadata.get('image_overlay') and e.metadata.get('image_review_state')=='keep_original'):
                        review_only.append(e.element_id)
                        continue
                    if not e.metadata.get('image_pending'):continue
                    state=e.metadata.get('image_review_state','pending')
                    if state=='keep_original':
                        review_only.append(e.element_id)
                    elif state!='manual_text' or e.metadata.get('image_location_required'):
                        review_only.append(e.element_id)
                        if not preflight_only:
                            report['issues'].append(self._issue(e,'image_reading_required',
                                '이미지 판독 또는 글자 위치 미확정: 검토 창에서 확인 후 수정 저장하세요.'))
                text_elements=[e for e in text_elements if e.element_id not in review_only]
                # Review placeholders contain no native PDF ink. Keep the actual
                # image as an obstacle, not the placeholder's whole-image box.
                text_elements = [e for e in text_elements if not (
                    (preflight_only and e.metadata.get('image_pending') and
                     (e.source_content==e.content or e.metadata.get('image_location_required'))) or
                    (e.metadata.get('image_location_required') and e.content.strip()=='[원본 이미지 유지]'))]
                # Reserve prose top-to-bottom without reordering vertical text, cells or overlays.
                prose_positions = [i for i,e in enumerate(text_elements) if e.metadata.get('prose_layout')
                                   and e.metadata.get('target_language','ko')=='ko' and e.bbox]
                ordered = sorted((text_elements[i] for i in prose_positions),
                                 key=lambda e:(e.page_num,e.bbox[1],e.bbox[0],e.element_id))
                for pos, item in zip(prose_positions,ordered):
                    text_elements[pos] = item
                fitting_page = None
                for el in text_elements:
                    if cancel_check:
                        cancel_check()
                    if fitting_page != el.page_num:
                        fitting_page = el.page_num
                        notify('문자 배치 준비', max(0, el.page_num), len(doc))
                    if not 0 <= el.page_num < len(doc):
                        report["issues"].append(self._issue(el, "page", "잘못된 페이지 번호입니다."))
                        continue
                    if el.translation_status != "translated" or not el.content.strip():
                        report["issues"].append(self._issue(el, "translation", "정상 번역 결과가 없습니다."))
                        continue
                    if el.metadata.get('image_pending') and preflight_only and (el.source_content==el.content or el.metadata.get('image_location_required')):
                        continue
                    if el.metadata.get('image_location_required') and el.content.strip()=='[원본 이미지 유지]':
                        continue
                    if el.metadata.get('image_location_required'):
                        report['issues'].append(self._issue(el,'image_reading_required','큰 이미지의 글자 위치 확인 필요: 원문 유지 시 [원본 이미지 유지]를 입력하세요. 위치 미확정 상태에서는 그림을 덮어쓰지 않습니다.'))
                        continue
                    if el.metadata.get('image_pending') and el.source_content==el.content and not preflight_only:
                        report['issues'].append(self._issue(el,'image_reading_required','이미지 판독 미확정: 검토 창에서 번역어를 입력하세요.'))
                        continue
                    if el.source_content == el.content:
                        continue  # Numbers and already-Korean text need no destructive edit.
                    alphas = {s.get('alpha', 255) for s in el.metadata.get('spans', []) if s.get('text', '').strip()}
                    alpha_safe = (len(alphas) == 1 and 0 < next(iter(alphas)) <= 255
                                  and el.metadata.get('writing_mode') != 'vertical-rl')
                    if alphas and alphas != {255} and not alpha_safe:
                        report['issues'].append(self._issue(el, 'unsupported_layout',
                            '서로 다른 투명도·보이지 않는 글자·반투명 세로쓰기는 수동 검토가 필요합니다.'))
                    for reason in el.metadata.get("review_reasons", []):
                        if reason == '반투명 텍스트는 수동 검토가 필요합니다.' and alpha_safe:
                            continue
                        report["issues"].append(self._issue(el, "unsupported_layout", reason))
                    rect = fitz.Rect(el.bbox) if el.bbox else fitz.Rect()
                    page = doc[el.page_num]
                    bounds = page.rect * page.derotation_matrix
                    if rect.is_empty or rect.is_infinite or not bounds.contains(rect):
                        report["issues"].append(self._issue(el, "bbox", "유효한 페이지 내부 영역이 아닙니다."))
                        continue
                    if not el.metadata.get("image_overlay") and not self._redaction_boxes(el):
                        report["issues"].append(self._issue(el, "source_geometry", "원문 글자 좌표가 없습니다."))
                        continue
                    missing = sorted({c for c in el.content if not c.isspace() and not font.has_glyph(ord(c))})
                    if missing:
                        report["issues"].append(self._issue(el, "font", f"폰트에 없는 글자: {''.join(missing[:20])}"))
                    size = max(float(el.metadata.get("fontsize", 12)), .1)
                    scale_low = max(self.min_scale, min(1., self.min_font_size / size))
                    color = int(el.metadata.get("color", 0)) & 0xffffff
                    if el.metadata.get('writing_mode') == 'vertical-rl':
                        plan = vertical_plan(el.content, rect, font, size, size * scale_low)
                        original_rect = list(rect)
                        if plan is None:
                            obstacles = [other.bbox for other in text_elements
                                if other is not el and other.page_num == el.page_num and other.bbox]
                            for candidate in panel_expansion_candidates(rect, page, size, obstacles):
                                plan = vertical_plan(el.content, candidate, font, size, size * scale_low)
                                if plan is not None:
                                    el.metadata.setdefault('source_bbox', original_rect)
                                    el.bbox = tuple(candidate)
                                    rect = candidate
                                    break
                        if plan is None:
                            unsupported = sorted({c.translate(VERTICAL_FORMS) for c in el.content
                                if not c.isspace() and not font.has_glyph(ord(c.translate(VERTICAL_FORMS)))})
                            report['issues'].append(self._issue(el, 'vertical_overflow',
                                ('세로쓰기 글꼴에서 지원하지 않는 문자: ' + ''.join(unsupported)
                                 if unsupported else '세로쓰기 영역의 열 수가 부족합니다. 안전한 여백 확장 후에도 번역문 전체를 배치할 수 없습니다.')))
                            continue
                        vertical_plans[el.element_id] = plan
                        grouped.setdefault(el.page_num, []).append((el, None, None, scale_low))
                        report['regions'].append({'element_id': el.element_id, 'page': el.page_num + 1,
                            'bbox': list(rect), 'source_bbox': el.metadata.get('source_bbox', list(rect)),
                            'writing_mode': 'vertical-rl', 'fontsize': plan[0], 'scale': plan[0] / size})
                        continue
                    # Do not fill the rectangular hull of text wrapping around art.
                    illustration_boxes = [r for e in elements
                        if e.element_type == ElementType.IMAGE and e.page_num == el.page_num and e.bbox
                        and e.element_id not in el.metadata.get("image_member_ids", [])
                        and not (fitz.Rect(e.bbox).contains(fitz.Rect(el.metadata.get('source_bbox',el.bbox)))
                                 and fitz.Rect(e.bbox).contains(rect))
                        for r in protected_rects(e)]
                    overlaps=[r for r in illustration_boxes if r.intersects(rect) and not r.contains(rect)]
                    if overlaps:
                        from src.parser import DocParser
                        safe=DocParser._avoid_foreground(rect,overlaps,rect.get_area()*.7)
                        if safe is None and all(r.y0<rect.y0 and r.y1<=rect.y0+rect.height*.6 for r in overlaps):
                            safe=DocParser._avoid_foreground(rect,overlaps,rect.get_area()*.35)
                        if safe is not None:
                            rect=safe;el.bbox=tuple(rect)
                    if any(r.intersects(rect) and not r.contains(rect) for r in illustration_boxes):
                        # Original text often sits on illustration panels by
                        # design; warn instead of blocking the whole document.
                        report.setdefault('warnings', []).append(self._issue(el, 'illustration_overlap',
                            '번역 영역이 캐릭터·지도 등 이미지 경계와 겹칩니다.'))
                    flags = int(el.metadata.get("flags", 0))
                    underline_plans[el.element_id] = self._mapped_underlines(el, page) or self._text_underlines(el, page)
                    if not underline_plans[el.element_id] and self._text_underlines(el, page, complete=False):
                        report.setdefault('warnings', []).append(self._issue(el, 'partial_underline',
                            '문장 일부의 밑줄이 원본 위치에 남아 있습니다. 수동 검토가 필요합니다.'))
                    css = ("@font-face {font-family: Translation; src: url(translation.ttf);}"
                           f"* {{margin:0; padding:0;}} div {{font-family:Translation; font-size:{size}pt;"
                           f"line-height:1.2; color:#{color:06x};"
                           f"font-weight:{'bold' if flags & 16 else 'normal'};"
                           f"font-style:{'italic' if flags & 2 else 'normal'};}}")
                    paragraphs = re.split(r'\n\s*\n', el.content)
                    body = ''.join('<div>' + html.escape(part).replace('\n', '<br>') + '</div>'
                                   for part in paragraphs)
                    if len(paragraphs) > 1:
                        css += 'div + div {margin-top:0.3em;}'
                    if el.metadata.get('paragraph_start') and not el.metadata.get('_coordinate_indent'):
                        css += 'div {text-indent:1em;}'
                    lines = el.metadata.get('line_regions', [])
                    parts = el.content.splitlines()
                    styled_body = False
                    if (len(lines) == len(parts) and len(lines) > 1 and len(paragraphs) == 1
                            and all(line.get('spans') and len({(s.get('color'), s.get('size'), s.get('flags'))
                                for s in line['spans'] if s.get('text', '').strip()}) == 1 for line in lines)):
                        # Keep title/subtitle font-size and emphasis differences.
                        styled = []
                        for line, part in zip(lines, parts):
                            dominant = max(line['spans'], key=lambda span: len(span['text']))
                            weight = 'bold' if dominant['flags'] & 16 else 'normal'
                            relative = dominant['size'] / size * 100
                            italic = 'italic' if dominant['flags'] & 2 else 'normal'
                            styled.append(f'<span style="font-size:{relative}%;font-weight:{weight};'
                                          f'font-style:{italic};color:#{int(dominant.get("color", color)):06x}">'
                                          + html.escape(part) + '</span>')
                        body = '<div>' + '<br>'.join(styled) + '</div>'
                        styled_body = True
                    if el.metadata.get('separate_cell'):
                        css += 'div {text-align:center;}'
                    elif len(lines) > 1:
                        centers = [(line['bbox'][0] + line['bbox'][2]) / 2 for line in lines]
                        lefts = [line['bbox'][0] for line in lines]
                        if max(centers) - min(centers) < size * .3 and max(lefts) - min(lefts) > size * .5:
                            css += 'div {text-align:center;}'

                    table_rect = self._table_cell_rect(el, page, elements)
                    styles = {(s.get('color'), s.get('size'), s.get('flags'))
                              for s in el.metadata.get('spans', []) if s.get('text','').strip()}
                    if len(styles) > 1 and not styled_body:
                        table_rect = None  # Do not flatten mixed runs while reflowing a cell.
                    prose = (table_rect is None and el.metadata.get('prose_layout')
                             and el.metadata.get('target_language','ko')=='ko'
                             and not any(el.metadata.get(k) for k in ('image_overlay',
                                         'separate_cell','protected_lines','review_reasons')) and len(styles)<=1)
                    if prose and el.metadata.get('hanging_indent') and not el.metadata.get('paragraph_chunk_index'):
                        indent = el.metadata['hanging_indent']
                        css += f'div {{padding-left:{indent}pt;text-indent:-{indent}pt;}}'
                    if prose and not el.metadata.get('preserve_line_breaks'):
                        body = ''.join('<div>'+html.escape(' '.join(p.splitlines()))+'</div>' for p in paragraphs)
                    if table_rect is not None:
                        rect = table_rect
                        el.bbox = tuple(rect)
                        table_text = el.content
                        if not el.metadata.get('preserve_line_breaks') and '\n' not in (el.source_content or '').strip() and '\n\n' not in table_text:
                            table_text = ' '.join(table_text.splitlines())
                        if not styled_body:
                            body = '<div>' + html.escape(table_text).replace('\n', '<br>') + '</div>'
                        css += 'div {text-align:left;line-height:1.2;}'

                    # Preserve short headings/labels as source lines before
                    # accepting a technically fitting but awkward wrapped result.
                    if (not prose and table_rect is None and len(el.content.strip()) <= (40 if size >= 14 else 12) and not el.metadata.get('separate_cell')
                            and (len(el.metadata.get('line_regions', [])) <= 1 or size >= 14)):
                        label_rect = self._single_line_space(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE], short_label=True)
                        label_css = css + 'div {white-space:nowrap;line-height:1.0;}'
                        label_spare, label_scale = self._probe_fit(label_rect, body, label_css, archive, scale_low, font_digest)
                        if label_spare >= 0:
                            el.bbox, rect, css = tuple(label_rect), label_rect, label_css
                    if el.metadata.get('image_overlay'):
                        label_css = css + 'div {line-height:1.0;}'
                        label_spare, _ = self._probe_fit(rect, body, label_css, archive, scale_low, font_digest)
                        if label_spare < 0:
                            candidate = self._image_label_space(el, page, text_elements)
                            label_spare, _ = self._probe_fit(candidate, body, label_css, archive, scale_low, font_digest)
                            if label_spare >= 0:
                                el.metadata.setdefault('source_bbox', list(rect))
                                el.metadata['image_erase_bbox'] = list(rect)
                                el.bbox, rect = tuple(candidate), candidate
                        if label_spare >= 0:
                            css = label_css
                    # Fit on a disposable page before removing any source characters.
                    spare, scale = self._probe_fit(rect, body, css, archive, scale_low, font_digest)
                    if table_rect is not None and spare < 0:
                        for leading in (1.1, 1.0):
                            cell_css = css + f'div {{line-height:{leading};}}'
                            spare, scale = self._probe_fit(rect, body, cell_css, archive, scale_low, font_digest)
                            if spare >= 0:
                                css = cell_css
                                break
                        if spare < 0:
                            report['issues'].append(self._issue(el, 'overflow',
                                f'최소 배율 {scale_low:.0%}에서 번역문이 표 셀에 들어가지 않습니다. 인접 셀은 보존했습니다.'))
                            continue
                    if table_rect is not None and spare > 1:
                        centered = fitz.Rect(rect)
                        centered.y0 += spare / 2
                        check_spare, check_scale = self._probe_fit(centered, body, css, archive, scale_low, font_digest)
                        if check_spare >= 0:
                            rect, spare, scale = centered, check_spare, check_scale
                            el.bbox = tuple(rect)
                    source_bbox = el.metadata.get('source_bbox', list(el.bbox))
                    fitted_leading = 1.2
                    details = {}
                    if prose:
                        plan = self._fit_prose(el,page,text_elements,
                            [e for e in elements if e.element_type==ElementType.IMAGE],body,css,archive,
                            font_digest,scale_low,cancel_check)
                        if not plan:
                            report['issues'].append(self._issue(el,'overflow',
                                f'최소 배율 {scale_low:.0%}에서 번역문이 영역에 들어가지 않습니다.'))
                            continue
                        rect,css,fitted_leading,spare,scale,details = plan
                        el.bbox = tuple(rect)
                    if spare < 0:
                        vertical = self._available_rect(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE], grow_width=False)
                        # Tight source leading can leave enough room for two
                        # lines, but not the normal 1.2 line-height. Preserve the
                        # words, font-size floor and horizontal footprint first.
                        for leading in (1.2, 1.1, 1.0):
                            candidate = vertical
                            candidate_css = css + f'div {{line-height:{leading};}}'
                            spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                            if spare >= 0:
                                candidate = self._trim_growth(candidate, rect, spare, body, candidate_css, archive, scale_low, font_digest)
                                css = candidate_css
                                fitted_leading = leading
                                el.bbox = tuple(candidate)
                                rect = candidate
                                break
                    if spare < 0:
                        candidate = self._available_rect(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE], grow_width=True)
                        if candidate.width > rect.width + .1:
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};}}'
                                spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                                if spare >= 0:
                                    candidate = self._trim_growth(candidate, rect, spare, body, candidate_css, archive, scale_low, font_digest)
                                    css, fitted_leading = candidate_css, leading
                                    el.bbox, rect = tuple(candidate), candidate
                                    break
                    if spare < 0:
                        # Use verified lateral whitespace only after the conservative
                        # column-width attempt fails. Existing panels/objects still bound it.
                        candidate = self._available_rect(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE],
                            flexible_width=True)
                        if candidate.width > rect.width + .1:
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};}}'
                                spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                                if spare >= 0:
                                    candidate = self._trim_growth(candidate, rect, spare, body, candidate_css, archive, scale_low, font_digest)
                                    css, fitted_leading = candidate_css, leading
                                    el.bbox, rect = tuple(candidate), candidate
                                    break
                    if spare < 0:
                        candidate = self._single_line_space(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE])
                        if candidate.width > rect.width + .1 or candidate.height > rect.height + .1:
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};}}'
                                spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                                if spare >= 0:
                                    css, fitted_leading = candidate_css, leading
                                    el.bbox, rect = tuple(candidate), candidate
                                    break
                    if spare < 0:
                        candidate = self._panel_space(el, page, text_elements,
                            [e for e in elements if e.element_type == ElementType.IMAGE])
                        if candidate.width > rect.width + .1:
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};text-align:center;}}'
                                spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                                if spare >= 0:
                                    css, fitted_leading = candidate_css, leading
                                    el.bbox, rect = tuple(candidate), candidate
                                    break
                    if spare < 0:
                        # Last resort: use the gap above as well, keeping column
                        # boundaries and all current neighboring placements.
                        for widen in (False, True):
                            candidate = self._available_rect(el, page, text_elements,
                                [e for e in elements if e.element_type == ElementType.IMAGE],
                                grow_width=widen, grow_up=True,
                                flexible_width=widen and not el.metadata.get('separate_cell'))
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};}}'
                                spare, scale = self._probe_fit(candidate, body, candidate_css, archive, scale_low, font_digest)
                                if spare >= 0:
                                    candidate = self._trim_growth(candidate, rect, spare, body, candidate_css, archive, scale_low, font_digest)
                                    css, fitted_leading = candidate_css, leading
                                    el.bbox, rect = tuple(candidate), candidate
                                    break
                            if spare >= 0:break
                    if spare < 0:
                        report["issues"].append(self._issue(el, "overflow",
                            f"최소 배율 {scale_low:.0%}에서 번역문이 영역에 들어가지 않습니다."))
                        continue
                    # A technically fitting box can still shrink readable source text
                    # below 8pt. Use verified free space before accepting that reduction.
                    if not prose and size >= 8 and size * scale < 8:
                        readable_floor = max(scale_low, 8 / size)
                        improved = False
                        for grow_width in (False, True):
                            candidate = self._available_rect(el, page, text_elements,
                                [e for e in elements if e.element_type == ElementType.IMAGE],
                                grow_width=grow_width)
                            for leading in (1.2, 1.1, 1.0):
                                candidate_css = css + f'div {{line-height:{leading};}}'
                                trial_spare, trial_scale = self._probe_fit(candidate, body, candidate_css,
                                    archive, readable_floor, font_digest)
                                if trial_spare >= 0 and size * trial_scale >= 8 - .001:
                                    candidate = self._trim_growth(candidate, rect, trial_spare, body,
                                        candidate_css, archive, readable_floor, font_digest)
                                    css, fitted_leading, scale_low = candidate_css, leading, readable_floor
                                    spare, scale = trial_spare, trial_scale
                                    el.bbox, rect = tuple(candidate), candidate
                                    improved = True
                                    break
                            if improved:
                                break
                    if any(r.intersects(rect) and not r.contains(rect) for r in illustration_boxes):
                        report.setdefault('warnings', []).append(self._issue(el, 'illustration_overlap',
                            '확장된 번역 영역이 이미지 경계와 겹칩니다.'))
                    # Prefer word boundaries only when the actual renderer can keep
                    # the same font size. A long Korean word must not cause a new
                    # overflow or smaller print merely to satisfy the wrapping rule.
                    word_body = korean_word_html(body)
                    word_wrap = False
                    if word_body != body:
                        word_spare, word_scale = self._probe_fit(rect, word_body, css, archive, scale_low, font_digest)
                        if word_spare >= 0 and word_scale >= scale - .0001:
                            body, scale = word_body, word_scale
                            word_wrap = True
                    if prose:
                        details['preferred_met'] = size*scale >= details['effective_floor']-.001
                        if not details['preferred_met']:
                            report.setdefault('warnings',[]).append(self._issue(el,'below_preferred',
                                f"본문 선호 하한 {details['effective_floor']:.1f}pt 미달 ({size*scale:.1f}pt)"))
                    grouped.setdefault(el.page_num, []).append((el, body, css, scale_low))
                    if size * scale < 8:
                        report.setdefault('warnings', []).append(self._issue(el, 'small_font',
                            f'작은 글씨 ({size * scale:.1f}pt): 확대 또는 인쇄 가독성을 확인하세요.'))
                    report["regions"].append({"element_id": el.element_id, "page": el.page_num + 1,
                        "joint_paragraph_layout": bool(el.metadata.get('joint_paragraph_layout')),
                        "member_ids": el.metadata.get('member_ids', [el.element_id]),
                        "bbox": list(el.bbox), "source_bbox": source_bbox,
                        "expanded": list(el.bbox) != source_bbox,
                        "foreground_avoided": bool(el.metadata.get('foreground_rects')),
                        "scale": scale, "fontsize": size * scale,
                        "line_height": fitted_leading, 'korean_word_wrap': word_wrap,
                        'member_count':len(el.metadata.get('member_ids',[el.element_id]))-el.metadata.get('ruby_count',0),
                        'ruby_count':el.metadata.get('ruby_count',0),
                        **{k:v for k,v in el.metadata.items() if k.startswith('paragraph_') or k in
                           ('column_id','prose_layout','source_line_count','parent_id','part_index')},**details})
                link_plans = {}
                for page_idx, entries in grouped.items():
                    page = doc[page_idx]
                    obstacles = [fitz.Rect(e.bbox) for e in text_elements if e.page_num==page_idx and e.bbox]
                    obstacles.extend(fitz.Rect(e.bbox) for e in elements if e.page_num==page_idx and e.bbox
                                     and e.element_type==ElementType.IMAGE and e.metadata.get('subrole')!='background')
                    obstacles.extend(fitz.Rect(d['rect'])+(-.1,-.1,.1,.1) for d in page.get_drawings()
                                     if d['rect'].height<2)
                    self._balance_prose(entries,report['regions'],archive,font_digest,obstacles,cancel_check)
                    for obstacle_issue in self._page_obstacle_issues(page, entries,
                            [e for e in elements if e.element_type == ElementType.IMAGE]):
                        if obstacle_issue.get('code') == 'illustration_overlap':
                            report.setdefault('warnings', []).append(obstacle_issue)
                        else:
                            report['issues'].append(obstacle_issue)
                    try:
                        link_plans[page_idx] = plan_links(page, [entry[0] for entry in entries])
                        report.setdefault('links', []).extend({'page': page_idx + 1,
                            'element_id': plan['element_id'], 'kind': plan['link']['kind'],
                            'click_bbox': list(plan['rect']),
                            'policy': 'translated_region' if plan['element_id'] else 'original'}
                            for plan in link_plans[page_idx])
                    except ValueError as exc:
                        report.setdefault('warnings', []).append({'page': page_idx + 1, 'code': 'link_overlap', 'reason': str(exc)})
                    if any(a.type[0] == fitz.PDF_ANNOT_REDACT for a in page.annots() or []):
                        report["issues"].append({"page": page_idx + 1, "code": "redactions",
                            "reason": "원본에 적용되지 않은 삭제 주석이 있습니다."})
                    retained = [e for e in text_elements if e.page_num == page_idx and
                                e.element_id not in {entry[0].element_id for entry in entries}]
                    for el, *_ in entries:
                        rect = fitz.Rect(el.bbox)
                        if any(rect.intersects(fitz.Rect(other.bbox)) for other in retained if other.bbox):
                            report["issues"].append(self._issue(el, "retained_overlap",
                                "번역 영역이 유지해야 하는 다른 텍스트와 겹칩니다."))
                        if any(other.element_id != el.element_id and rect.intersects(fitz.Rect(other.bbox))
                               for other, *_ in entries):
                            report["issues"].append(self._issue(el, "translation_overlap",
                                "번역 영역끼리 겹쳐 별도 배치 검토가 필요합니다."))
                if report["issues"]:
                    raise LayoutReviewRequired(report["issues"], report_path)
                if preflight_only:
                    report['status'] = 'preflight_passed'
                    report['note'] = '짧은 검증용 글자로 구조를 검사한 결과이며 실제 번역문 배치 성공을 보장하지 않습니다.'
                    write_json_atomic(report_path, report)
                    return True
                for page_idx in range(len(doc)):
                    notify('페이지 배치·배경 검사', page_idx, len(doc))
                    if cancel_check:
                        cancel_check()
                    page = doc[page_idx]
                    entries = grouped.get(page_idx, [])
                    # Editing uses unrotated coordinates. In particular, MuPDF's
                    # HTML form placement otherwise offsets rotated CropBoxes.
                    original_rotation = page.rotation
                    page_links = link_plans.get(page_idx, [])
                    detach_links(page, page_links)
                    page.set_rotation(0)
                    underline_boxes = []
                    for el, *_ in entries:
                        for drawing in underline_plans.get(el.element_id, []):
                            pad = drawing['width']/2 + .2
                            box = fitz.Rect(drawing['rect']) + (-pad, -pad, pad, pad)
                            underline_boxes.append(box)
                            page.add_redact_annot(box, fill=False, cross_out=False)
                    underline_edit_boxes[page_idx] = underline_boxes
                    if underline_boxes:
                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                            graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                            text=fitz.PDF_REDACT_TEXT_NONE)
                    for el, *_ in entries:
                        for rect in self._redaction_boxes(el):
                            page.add_redact_annot(rect, fill=False, cross_out=False)
                    if entries:
                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                            graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)
                        # Some embedded fonts use different glyph extents during
                        # redaction than text extraction. Retry only failed regions,
                        # using their own character boxes (never the whole paragraph).
                        retry_boxes = []
                        for el, *_ in entries:
                            if page.get_text("text", clip=self._edited_rect(el)).strip():
                                for char in el.metadata.get('chars', []):
                                    rect = fitz.Rect(char['bbox'])
                                    if not rect.is_empty and not rect.is_infinite:
                                        # Font metrics can differ by a fraction of a
                                        # point; include a bounded 0.5pt tolerance.
                                        retry_boxes.append(rect + (-.5, -.5, .5, .5))
                        if retry_boxes:
                            for rect in retry_boxes:
                                page.add_redact_annot(rect, fill=False, cross_out=False)
                            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                text=fitz.PDF_REDACT_TEXT_REMOVE)
                        for el, *_ in entries:
                            if page.get_text("text", clip=self._edited_rect(el)).strip():
                                raise LayoutReviewRequired([self._issue(el, "source_text_remaining",
                                    "교체 영역에 원문 텍스트가 남아 있습니다.")], report_path)
                    for el, body, css, scale_low in entries:
                        if el.metadata.get('image_overlay'):
                            page.draw_rect(fitz.Rect(el.metadata.get('image_erase_bbox', self._edited_rect(el))), color=None, fill=(1,1,1), overlay=True)
                        visual_clip = fitz.Rect(el.bbox) * page.rotation_matrix
                        before_ink = page.get_pixmap(matrix=fitz.Matrix(2,2), clip=visual_clip, alpha=False)
                        if el.element_id in vertical_plans:
                            draw_vertical(page, vertical_plans[el.element_id], font_file,
                                          int(el.metadata.get('color', 0)))
                        else:
                            spare, scale = page.insert_htmlbox(fitz.Rect(el.bbox), body, css=css,
                                archive=archive, scale_low=scale_low, overlay=True,
                                opacity=next((s.get('alpha', 255) / 255 for s in el.metadata.get('spans', [])
                                              if s.get('text', '').strip()), 1))
                            if spare < 0:
                                raise LayoutReviewRequired([self._issue(el, "overflow", "최종 배치에 실패했습니다.")], report_path)
                        after_ink = page.get_pixmap(matrix=fitz.Matrix(2,2), clip=visual_clip, alpha=False)
                        visible = self._visible_change(before_ink, after_ink)
                        report.setdefault('visibility_checks', []).append({'element_id':el.element_id,
                            'page':el.page_num+1, 'visible':visible})
                        if el.content.strip() and not visible:
                            raise LayoutReviewRequired([self._issue(el, 'invisible_translation',
                                '번역 글자를 삽입했지만 화면 변화가 없습니다. 글자색·투명도·배경을 확인하세요.')], report_path)
                        # Check separate rendered runs, so a visible title cannot hide an invisible body.
                        for block in page.get_text('dict', clip=fitz.Rect(el.bbox))['blocks']:
                            for line in block.get('lines', []):
                                for span in line.get('spans', []):
                                    if not span.get('text', '').strip():
                                        continue
                                    sample_rect = fitz.Rect(span['bbox']) * page.rotation_matrix * fitz.Matrix(2,2)
                                    if not self._visible_change(before_ink, after_ink, sample_rect):
                                        raise LayoutReviewRequired([self._issue(el, 'partial_invisible_translation',
                                            '번역문 일부가 화면에 표시되지 않습니다: ' + span['text'][:40])], report_path)
                        if el.element_id in vertical_plans:
                            continue
                        underlines = underline_plans.get(el.element_id, [])
                        if underlines:
                            styles = underlines if any('target_range' in u for u in underlines) else underlines[:1]
                            for style in styles:
                                self._draw_translated_underlines(page, fitz.Rect(el.bbox), body, css,
                                                                archive, scale_low, style)
                    if page_links:
                        page = restore_links(page, page_links)
                    page.set_rotation(original_rotation)
                    page = doc.reload_page(page)
                    if link_signature(page, destinations_only=True) != link_signature(original[page_idx], destinations_only=True):
                        raise LayoutReviewRequired([{'page': page_idx + 1, 'code': 'link_verification',
                            'reason': '복원한 링크 개수 또는 이동 대상이 원본과 다릅니다.'}], report_path)
                    # Compare the rendered page outside all replacement regions.
                    before = original[page_idx].get_pixmap(alpha=False)
                    after = page.get_pixmap(alpha=False)
                    regions = [r * page.rotation_matrix for e, *_ in entries
                               for r in self._visual_edit_regions(e)]
                    regions.extend(box * page.rotation_matrix for box in underline_boxes)
                    difference = self._outside_difference(before, after, regions)
                    report["pages"].append({"page": page_idx + 1, "outside_changed_channels": difference,
                        "rotation": page.rotation, "mediabox": list(page.mediabox), "cropbox": list(page.cropbox)})
                    if difference:
                        raise LayoutReviewRequired([{"page": page_idx + 1, "code": "visual_difference",
                            "reason": "번역 영역 바깥의 화면이 원본과 달라졌습니다."}], report_path)
                fd, temporary_pdf = tempfile.mkstemp(dir=output.parent, suffix=".pdf")
                os.close(fd)
                # HTML regions may each embed the full CJK font. Subset unused
                # glyphs and deduplicate streams before saving large documents.
                notify('글꼴 정리', 0, 0)
                doc.subset_fonts()
                notify('PDF 파일 저장', 0, 0)
                expected_links = [link_signature(page) for page in doc]
                doc.save(temporary_pdf, garbage=4, deflate=True)
                with fitz.open(temporary_pdf) as saved:
                    for page_idx in range(len(doc)):
                        if link_signature(saved[page_idx]) != expected_links[page_idx]:
                            raise LayoutReviewRequired([{'page': page_idx + 1, 'code': 'link_verification',
                                'reason': '저장 후 링크의 이동 대상 또는 클릭 영역이 달라졌습니다.'}], report_path)
                    if len(saved) != len(original):
                        raise RuntimeError("출력 PDF의 페이지 수가 원본과 다릅니다.")
                    for idx in range(len(saved)):
                        notify('저장 후 페이지 검증', idx, len(saved))
                        if (saved[idx].mediabox != original[idx].mediabox or
                            saved[idx].cropbox != original[idx].cropbox or
                            saved[idx].rotation != original[idx].rotation):
                            raise RuntimeError(f"{idx + 1}페이지 크기 또는 회전이 변경되었습니다.")
                        regions = [r * saved[idx].rotation_matrix
                                   for e, *_ in grouped.get(idx, [])
                                   for r in self._visual_edit_regions(e)]
                        regions.extend(box * saved[idx].rotation_matrix for box in underline_edit_boxes.get(idx, []))
                        if self._outside_difference(original[idx].get_pixmap(alpha=False),
                                                    saved[idx].get_pixmap(alpha=False), regions):
                            raise LayoutReviewRequired([{"page": idx + 1, "code": "saved_visual_difference",
                                "reason": "저장 후 번역 영역 바깥의 화면이 변경되었습니다."}], report_path)
                        # Images under replacement text must also remain intact.
                        image_state = lambda page: [(i["bbox"], i["transform"], i["digest"])
                                                     for i in page.get_image_info(hashes=True)]
                        if image_state(original[idx]) != image_state(saved[idx]):
                            raise LayoutReviewRequired([{"page": idx + 1, "code": "image_difference",
                                "reason": "이미지 내용 또는 위치가 변경되었습니다."}], report_path)
                    for el in text_elements:
                        if el.source_content == el.content:
                            continue
                        if (el.metadata.get('image_location_required') and
                                el.content.strip() == '[원본 이미지 유지]'):
                            continue
                        extracted = saved[el.page_num].get_text("text", clip=fitz.Rect(el.bbox))
                        normalize = lambda text: "".join(unicodedata.normalize("NFKC", text).split())
                        expected = el.content
                        if el.metadata.get('writing_mode') == 'vertical-rl':
                            extracted = extracted_vertical(saved[el.page_num], el.bbox)
                            expected = expected.translate(VERTICAL_FORMS)
                        if normalize(expected) not in normalize(extracted):
                            raise LayoutReviewRequired([self._issue(el, "text_verification",
                                "저장한 PDF에서 번역문 전체를 확인하지 못했습니다.")], report_path)
                if cancel_check:
                    cancel_check()
                os.replace(temporary_pdf, output)
                temporary_pdf = None
                report["status"] = "completed"
                self.last_report = report
                for name, action in (
                    ('완료 상태 알림', lambda: notify('저장·검증 완료', len(doc), len(doc))),
                    ('PDF 보고서 저장', lambda: write_json_atomic(report_path, report)),
                ):
                    try:
                        action()
                    except Exception as auxiliary_error:
                        warning = f'PDF 저장 완료. {name} 실패: {auxiliary_error}'
                        self.output_warnings.append(warning)
                        report.setdefault('warnings', []).append({'code': 'post_save_warning', 'reason': warning})
                        logging.getLogger(__name__).warning(warning)
                return True
        except Exception as exc:
            report["status"] = "needs_review" if isinstance(exc, LayoutReviewRequired) else "failed"
            if isinstance(exc, LayoutReviewRequired):
                report["issues"] = exc.issues
            else:
                report["error"] = str(exc)
            write_json_atomic(report_path, report)
            raise
        finally:
            if temporary_pdf and os.path.exists(temporary_pdf):
                os.remove(temporary_pdf)

if __name__ == "__main__":
    merger = MarkdownMerger()
    test_dir = "data/test_chunks"
    os.makedirs(test_dir, exist_ok=True)
    with open(os.path.join(test_dir, "chunk_000.md"), "w", encoding="utf-8") as f:
        f.write("# Chunk 0\nContent 0")
    with open(os.path.join(test_dir, "chunk_001.md"), "w", encoding="utf-8") as f:
        f.write("# Chunk 1\nContent 1")
    test_out = "data/output/test_merged.md"
    os.makedirs(os.path.dirname(test_out), exist_ok=True)
    merger.merge_chunks(test_dir, test_out)
    logging.info(f"Test complete. Check {test_out}")
