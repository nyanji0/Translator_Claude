from pathlib import Path
from typing import Callable, List, Optional

from src.models import ElementType, ParsedElement


class DocParser:
    """Extract translation regions; PDF artwork is retained by the exporter.

    Coordinates are unrotated (x0, y0, x1, y1) PDF points. Extracted images
    serve Markdown/DOCX only, never reconstruction of the translated PDF.
    """

    def __init__(self):
        self.page_info = []
        self.review_issues = []
        self.preserved_image_text = []

    @staticmethod
    def _fully_covered_text(spans, trace, drawings, page=None):
        """Only discard text proven covered by later opaque rectangular fills.

        Matching actual span text avoids confusing a visible replacement title
        with an older title at the same location. Partial coverage stays reviewable.
        """
        import fitz
        normalize = lambda s: ''.join(s.split())
        visible = [s for s in spans if normalize(s['text'])]
        if not visible:
            return False
        for span in visible:
            box = fitz.Rect(span['bbox'])
            matches = [s for s in trace if
                fitz.Rect(s['bbox']).x0 >= box.x0-1 and fitz.Rect(s['bbox']).x1 <= box.x1+1 and
                abs(s.get('size',span['size'])-span['size']) < .2 and
                abs((s['bbox'][1]+s['bbox'][3])/2-(box.y0+box.y1)/2) < max(1,span['size']*.3)]
            matches.sort(key=lambda s:s['seqno'])
            if not matches or normalize(''.join(chr(c[0]) for s in matches for c in s.get('chars', []))) != normalize(span['text']):
                return False
            last = max(s['seqno'] for s in matches)
            if not any(d.get('seqno', -1) > last and d.get('fill') is not None and
                d.get('fill_opacity', 1) == 1 and len(d.get('items', [])) == 1 and
                d['items'][0][0] == 're' and
                fitz.Rect(d['items'][0][1]).contains(fitz.Rect(span['bbox'])) for d in drawings):
                return False
        # fill_opacity=1 alone does not imply occlusion: Multiply and soft masks
        # can leave the original ink visible. Fail closed without rendering proof.
        if page is None:
            return False
        try:
            with fitz.open() as probe:
                probe.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
                trial = probe[0]
                box = fitz.Rect(visible[0]['bbox'])
                for span in visible[1:]:
                    box |= fitz.Rect(span['bbox'])
                clip = (box + (-2,-2,2,2)) * page.rotation_matrix
                clip &= page.rect
                if clip.is_empty or clip.get_area()*4 > 8_000_000:
                    return False
                def pixels(p):
                    pix = p.get_pixmap(matrix=fitz.Matrix(2,2), clip=clip,
                                       colorspace=fitz.csRGB, alpha=False, annots=False)
                    return pix.width, pix.height, pix.samples
                original = pixels(page)
                # Cloning may change optional-content state. Never infer hidden
                # ink from a copy which does not render identically to the source.
                if pixels(trial) != original:
                    return False
                for span in visible:
                    trial.add_redact_annot(fitz.Rect(span['bbox']), fill=False)
                trial.apply_redactions(images=0, graphics=0, text=0)
                # If other visible text overlaps this box it may also be removed;
                # any pixel change conservatively keeps this candidate for review.
                return pixels(trial) == original
        except Exception:
            import logging
            logging.getLogger(__name__).warning('텍스트 가림 렌더링 확인 실패: 번역 대상을 유지합니다.', exc_info=True)
            return False

    @staticmethod
    def _visible_type3_glyphs(page, trace):
        """Recover simple opaque Type3 fills, confirmed by text-only removal.

        MuPDF reports these glyphs as paths followed by ignored text. Merely
        finding a nearby path is insufficient: it must disappear when its text
        is removed, while ordinary artwork survives.
        """
        import fitz
        from collections import Counter

        names = {f[3] or 'Unnamed-T3' for f in page.get_fonts(full=True) if f[2] == 'Type3'}
        if not names:
            return {}
        drawings = page.get_drawings()
        by_seq = {d['seqno']: d for d in drawings}
        candidates = []
        for span in trace:
            if span['font'] not in names or span['type'] != 3 or len(span['chars']) != 1:
                continue
            drawing = by_seq.get(span['seqno'] - 1)
            if not drawing or drawing['type'] != 'f' or drawing.get('fill_opacity') != 1:
                continue
            box = fitz.Rect(span['bbox']) + (-2, -2, 2, 2)
            if not box.contains(drawing['rect']) or drawing['rect'].is_empty:
                continue
            candidates.append((span, drawing))
        if not candidates:
            return {}
        def signature(d):
            return repr((d['items'], d['rect'], d.get('fill'), d.get('color'),
                         d.get('fill_opacity'), d.get('stroke_opacity')))
        with fitz.open() as probe:
            probe.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
            trial = probe[0]
            trial.set_rotation(0)
            for span, _ in candidates:
                r = fitz.Rect(span['chars'][0][3])
                trial.add_redact_annot(fitz.Rect(r.x0 + r.width*.1, r.y0 + r.height*.4,
                                                r.x1 - r.width*.1, r.y1 - r.height*.4), fill=False)
            trial.apply_redactions(images=0, graphics=0, text=0)
            removed = Counter(map(signature, drawings)) - Counter(map(signature, trial.get_drawings()))
        result = {}
        for span, drawing in candidates:
            key = signature(drawing)
            if removed[key] > 0:
                removed[key] -= 1
                char = span['chars'][0]
                result[(chr(char[0]), tuple(round(v, 3) for v in char[2]))] = {
                    'seqno': span['seqno'], 'bbox': list(drawing['rect']),
                    'color': tuple(drawing['fill'])}
        return result

    @staticmethod
    def _avoid_foreground(box, obstacles, minimum_area):
        """Bounded rectangle subtraction; never expand outside the source box."""
        import fitz
        candidates=[fitz.Rect(box)]
        for obstacle in obstacles:
            obstacle=fitz.Rect(obstacle)
            if not obstacle.intersects(fitz.Rect(box)):
                continue
            blocked=obstacle+(-.5,-.5,.5,.5)
            next_boxes={}
            for rect in candidates:
                if not rect.intersects(blocked):
                    parts=[rect]
                else:
                    x0,y0,x1,y1=rect
                    parts=[fitz.Rect(x0,y0,min(x1,blocked.x0),y1),
                           fitz.Rect(max(x0,blocked.x1),y0,x1,y1),
                           fitz.Rect(x0,y0,x1,min(y1,blocked.y0)),
                           fitz.Rect(x0,max(y0,blocked.y1),x1,y1)]
                for part in parts:
                    if not part.is_empty and part.get_area()>=minimum_area:
                        next_boxes[tuple(part)]=part
            candidates=sorted(next_boxes.values(),key=lambda r:r.get_area(),reverse=True)[:32]
            if not candidates:return None
        return max(candidates,key=lambda r:r.get_area()) if candidates else None

    @staticmethod
    def _border_contact_box(box, drawing):
        """Recognize only sub-0.05pt contact with a simple thin filled border.

        Images, complex paths and lines through text remain foreground hazards.
        Return an inset layout rectangle, never remove the original artwork.
        """
        import fitz
        if not drawing or drawing.get('type') != 'f':
            return None
        items = drawing.get('items', [])
        if len(items) != 1 or items[0][0] != 're':
            return None
        r = fitz.Rect(items[0][1]); box = fitz.Rect(box)
        overlap = box & r
        if overlap.is_empty:
            return None
        result = fitz.Rect(box)
        tolerance = .05
        if 0 < r.width <= 1 and r.height >= 5 * r.width:
            if r.x0 >= box.x1 - tolerance and r.x1 >= box.x1:
                result.x1 = r.x0 - .5
            elif r.x1 <= box.x0 + tolerance and r.x0 <= box.x0:
                result.x0 = r.x1 + .5
            else:
                return None
        elif 0 < r.height <= 1 and r.width >= 5 * r.height:
            if r.y0 >= box.y1 - tolerance and r.y1 >= box.y1:
                result.y1 = r.y0 - .5
            elif r.y1 <= box.y0 + tolerance and r.y0 <= box.y0:
                result.y0 = r.y1 + .5
            else:
                return None
        else:
            return None
        return result if not result.is_empty else None

    def _convert_text_to_markdown(self, text: str) -> str:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.lstrip().startswith("* "):
                lines[i] = " " * (len(line) - len(line.lstrip())) + "- " + line.lstrip()[2:]
        return "\n".join(lines)

    def parse_to_markdown(self, file_path: str, base_dir: Optional[str] = None) -> str:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(file_path)
        if path.suffix.lower() == ".md":
            return str(path)
        output_dir = Path(base_dir) if base_dir else path.parent
        output_dir.mkdir(parents=True, exist_ok=True)
        elements = self.parse_to_elements(str(path), str(output_dir))
        content = "\n\n".join(
            f"![image](images/{el.content})" if el.element_type == ElementType.IMAGE else el.content
            for el in elements
        )
        output = output_dir / f"{path.stem}_converted.md"
        output.write_text(self._convert_text_to_markdown(content), encoding="utf-8")
        return str(output)

    def _parse_with_raw_text(self, input_path: str) -> List[ParsedElement]:
        text = Path(input_path).read_text(encoding="utf-8")
        return [ParsedElement(text, ElementType.TEXT, metadata={"role": "content"},
                              element_id="text_000000", source_content=text)] if text.strip() else []

    def _parse_with_pymupdf_structured(self, input_path: str, log: Callable,
                                     image_dir: Optional[str]) -> List[ParsedElement]:
        import fitz

        elements = []
        if image_dir:
            Path(image_dir).mkdir(parents=True, exist_ok=True)
        with fitz.open(input_path) as doc:
            if doc.needs_pass:
                raise ValueError("암호화된 PDF입니다. 암호를 해제한 사본을 선택해 주세요.")
            if doc.get_ocgs():
                self.review_issues.append({"code": "optional_content", "page": None,
                    "reason": "OCG 레이어가 있는 PDF는 레이어 소속 보존을 수동 검토해야 합니다."})
            for page_idx, page in enumerate(doc):
                page_start = len(elements)
                self.page_info.append({"page": page_idx + 1, "mediabox": list(page.mediabox),
                                       "cropbox": list(page.cropbox), "rotation": page.rotation})
                text_count = 0
                image_count = 0
                blocks = page.get_text("rawdict")["blocks"]
                trace = page.get_texttrace()
                type3_glyphs = self._visible_type3_glyphs(page, trace)
                visible_type3_seq = {g['seqno'] for g in type3_glyphs.values()}
                from src.pdf_image_ink import image_ink_by_bbox
                image_ink = image_ink_by_bbox(page)
                paint_ops = page.get_bboxlog()
                drawings_by_seq = {d['seqno']: d for d in page.get_drawings()}
                for block_idx, block in enumerate(blocks):
                    bbox = tuple(block["bbox"])
                    element_id = f"page_{page_idx + 1:04d}_block_{block_idx:04d}"
                    if block["type"] == 0:
                        spans, lines, chars, directions = [], [], [], []
                        line_regions = []
                        for line in block["lines"]:
                            span_start, char_start = len(spans), len(chars)
                            directions.append(list(line["dir"]))
                            line_text = ""
                            for span in line["spans"]:
                                glyphs = [type3_glyphs.get((ch['c'], tuple(round(v, 3) for v in ch['origin'])))
                                          for ch in span['chars'] if ch['c'].strip()]
                                recovered = bool(glyphs) and all(glyphs)
                                color = span['color']
                                if recovered:
                                    rgb = glyphs[0]['color']
                                    color = sum(round(v * 255) << shift for v, shift in zip(rgb, (16, 8, 0)))
                                    for glyph in glyphs:
                                        bbox = tuple(fitz.Rect(bbox) | fitz.Rect(glyph['bbox']))
                                text = "".join(ch["c"] for ch in span["chars"])
                                line_text += text
                                ink = [fitz.Rect(g['bbox']) for g in glyphs] if recovered else [
                                    fitz.Rect(ch['bbox']) for ch in span['chars'] if ch['c'].strip()]
                                span_box = fitz.Rect(span['bbox'])
                                if ink and not recovered and line.get("wmode", 0) == 0 and tuple(line["dir"]) == (1, 0):
                                    span_box = fitz.Rect(ink[0])
                                    for r in ink[1:]: span_box |= r
                                spans.append({"text": text, "bbox": list(span_box),
                                    "font": span["font"], "size": span["size"],
                                    "flags": span["flags"], "color": color,
                                    "alpha": 255 if recovered else span.get("alpha", 255),
                                    "type3_recovered": recovered})
                                chars.extend({"c": ch["c"], "bbox": list(ch["bbox"])}
                                             for ch in span["chars"] if ch["c"].strip())
                            lines.append(line_text)
                            ink_spans = [s for s in spans[span_start:] if s['text'].strip()]
                            line_box = fitz.Rect(line['bbox'])
                            if ink_spans and line.get("wmode", 0) == 0 and tuple(line["dir"]) == (1, 0) and not any(s.get("type3_recovered") for s in ink_spans):
                                line_box = fitz.Rect(ink_spans[0]['bbox'])
                                for s in ink_spans[1:]: line_box |= fitz.Rect(s['bbox'])
                            line_regions.append({"text": line_text.strip(), "paragraph_start": line_text.startswith("\u3000"), "bbox": list(line_box),
                                "spans": spans[span_start:], "chars": chars[char_start:]})
                        ink_lines = [r for r in line_regions if r['text']]
                        if ink_lines and all(l.get("wmode", 0) == 0 and tuple(l["dir"]) == (1, 0) for l in block["lines"]) and not any(s.get("type3_recovered") for s in spans):
                            ink_box = fitz.Rect(ink_lines[0]['bbox'])
                            for r in ink_lines[1:]: ink_box |= fitz.Rect(r['bbox'])
                            bbox = tuple(ink_box)
                        vertical = all(line.get('wmode') == 1 and
                            abs(line['dir'][0]) < .01 and abs(line['dir'][1] - 1) < .01
                            for line in block['lines'])
                        if vertical:
                            # Punctuation can be narrower than a full-width glyph;
                            # cluster column centers before ordering glyphs by height.
                            columns = []
                            for line, value in sorted(zip(block['lines'], lines),
                                    key=lambda pair: -(pair[0]['bbox'][0] + pair[0]['bbox'][2]) / 2):
                                center = (line['bbox'][0] + line['bbox'][2]) / 2
                                tolerance = max(2., max(s['size'] for s in line['spans']) * .45)
                                if not columns or abs(columns[-1][0] - center) > tolerance:
                                    columns.append((center, []))
                                columns[-1][1].append((line['bbox'][1], value))
                            vertical_source = ''.join(value for _, column in columns
                                                      for _, value in sorted(column))
                        text = vertical_source.strip() if vertical else "\n".join(lines).strip()
                        if not text:
                            continue
                        if self._fully_covered_text(spans, trace, drawings_by_seq.values(), page):
                            self.preserved_image_text.append({'page': page_idx+1, 'element_id': element_id,
                                'source': text, 'reason': '뒤에 그려진 불투명 사각형으로 완전히 가려진 텍스트: 번역 제외'})
                            continue
                        text_count += 1
                        dominant = max(spans, key=lambda s: len(s["text"].strip()))
                        issues = []
                        if not vertical and any(line.get("wmode", 0) != 0 for line in block["lines"]):
                            issues.append("세로쓰기 영역은 수동 배치가 필요합니다.")
                        if not vertical and any(abs(d[0] - 1) > 0.01 or abs(d[1]) > 0.01 for d in directions):
                            issues.append("회전된 텍스트 영역은 수동 배치가 필요합니다.")
                        alphas = {s['alpha'] for s in spans if s['text'].strip()}
                        if alphas == {0} and any(b.get('type') == 1 and
                                (fitz.Rect(b['bbox']) + (-1, -1, 1, 1)).contains(fitz.Rect(bbox)) for b in blocks):
                            # Invisible search text over raster lettering is not visible ink.
                            # Retain the source image; replacing only this text creates duplicate titles.
                            log(f'[WARN] {page_idx + 1}페이지 {element_id}: 이미지 제목 원본 유지 (검색용 투명 텍스트 번역 제외): {text}')
                            self.preserved_image_text.append({'page': page_idx + 1, 'element_id': element_id,
                                'source': text, 'reason': '이미지 속 글자는 원본 유지; 투명 검색용 텍스트 제외'})
                            text_count -= 1
                            continue
                        if alphas != {255} and (len(alphas) != 1 or min(alphas) <= 0 or vertical):
                            issues.append("반투명 텍스트는 수동 검토가 필요합니다.")
                        box = fitz.Rect(bbox)
                        matched = [s for s in trace if fitz.Rect(s["bbox"]).intersects(box)
                                   and any(not chr(c[0]).isspace() for c in s.get('chars', []))]
                        source_box = fitz.Rect(box)
                        if vertical:
                            for span in matched:
                                if span.get('wmode') == 1:
                                    source_box |= fitz.Rect(span['bbox'])
                        foreground = []
                        layout_box = fitz.Rect(box)
                        if matched:
                            if any(s.get("type") == 3 and s['seqno'] not in visible_type3_seq for s in matched):
                                issues.append("보이지 않는 OCR 텍스트가 포함된 영역입니다.")
                            # Keep every later foreground object, including those between
                            # text spans. A shallow top-edge collision can be avoided by
                            # placing new ink below that object, without changing its order.
                            first_text = min(s["seqno"] for s in matched)
                            foreground_ops = [(seq, kind, rect) for seq, (kind, rect) in enumerate(paint_ops)
                                if seq > first_text and seq not in visible_type3_seq and
                                kind in ('fill-image', 'fill-path') and fitz.Rect(rect).intersects(box)
                                and (kind != 'fill-image' or any(
                                    fitz.Rect(r).intersects(fitz.Rect(c['bbox']))
                                    for r in image_ink.get(tuple(round(v,3) for v in rect), [rect]) for c in chars))
                                # Table rows can contain several cells in one text block.
                                # A later cell background is not in front of that cell's
                                # text merely because an earlier cell was drawn first.
                                and any(s['seqno'] < seq and any(
                                    fitz.Rect(char['bbox']).intersects(fitz.Rect(s['bbox'])) and
                                    fitz.Rect(char['bbox']).intersects(fitz.Rect(rect))
                                    for char in chars) for s in matched)
                                and seq not in {g['seqno'] - 1 for g in type3_glyphs.values()}]
                            foreground = [list(rect) for _, _, rect in foreground_ops]
                            unsafe = False
                            avoidable = []
                            for seq, kind, rect in foreground_ops:
                                drawing = drawings_by_seq.get(seq, {})
                                r = fitz.Rect(rect)
                                if (kind == 'fill-path' and len(drawing.get('items', [])) == 1 and
                                    drawing['items'][0][0] == 're' and drawing.get('fill_opacity',1) == 1 and
                                    r.height <= 1 and any(
                                        abs(r.x0-line['bbox'][0]) <= 1 and abs(r.x1-line['bbox'][2]) <= 1 and
                                        (-dominant['size']*.1 <= r.y0-line['bbox'][3] <= dominant['size']*.35 or
                                         any(s.get('dir') == (1.0,0.0) and s.get('chars') and
                                             abs(s['bbox'][0]-line['bbox'][0]) <= 1 and
                                             abs(s['bbox'][2]-line['bbox'][2]) <= 1 and
                                             0 <= r.y0-s['chars'][0][2][1] <= dominant['size']*.35
                                             for s in matched))
                                        for line in line_regions)):
                                    # Text-width underline, handled by underline mapping.
                                    foreground.remove(list(rect))
                                    continue
                                inset = self._border_contact_box(box, drawings_by_seq.get(seq)) if kind == 'fill-path' else None
                                if inset is not None:
                                    layout_box &= inset
                                    continue
                                r = fitz.Rect(rect)
                                if kind == 'fill-image':
                                    avoidable.extend(fitz.Rect(part) for part in image_ink.get(
                                        tuple(round(v,3) for v in rect), [rect])
                                        if fitz.Rect(part).intersects(box))
                                    continue
                                if (not vertical and r.y0 <= box.y0 + 1 and
                                        r.y1 <= box.y0 + box.height * .55):
                                    layout_box.y0 = max(layout_box.y0, r.y1 + .5)
                                else:
                                    if (not vertical and drawing.get('type') == 'f' and
                                          len(drawing.get('items',[])) == 1 and
                                          drawing['items'][0][0] == 're' and r.height <= 1 and
                                          r.y0 >= box.y1 - min(1,box.height*.1)):
                                        # Partial underlines and their square end caps:
                                        # retain the drawing, place translated ink above it.
                                        avoidable.append(r)
                                    else:
                                        unsafe = True
                            if avoidable:
                                safe=self._avoid_foreground(layout_box,avoidable,box.get_area()*.7)
                                # Preserve the existing top-edge avoidance route;
                                # final font fitting still validates the reduced height.
                                if safe is None and not vertical and all(
                                        r.y0 <= box.y0+1 and r.y1 <= box.y0+box.height*.55
                                        for r in avoidable):
                                    safe=self._avoid_foreground(layout_box,avoidable,box.get_area()*.4)
                                if safe is not None:layout_box=safe
                                else:unsafe=True
                            if unsafe:
                                issues.append("원문 앞에 겹치는 이미지·도형이 있어 겹침 순서 검토가 필요합니다.")
                        elements.append(ParsedElement(text, ElementType.TEXT, bbox, page_idx,
                            {"role": "content", "spans": spans, "chars": chars, "line_regions": line_regions,
                             "fontsize": dominant["size"], "color": dominant["color"],
                             "flags": dominant["flags"], "directions": directions,
                             "writing_mode": 'vertical-rl' if vertical else 'horizontal',
                             "vertical_source": vertical_source if vertical else '',
                             "source_bbox": list(source_box), "layout_bbox": list(layout_box),
                             "foreground_rects": foreground,
                             "review_reasons": issues}, len(elements), element_id, text))
                    elif block["type"] == 1:
                        image_count += 1
                        name = f"{element_id}.{block.get('ext', 'png')}"
                        if image_dir:
                            (Path(image_dir) / name).write_bytes(block["image"])
                        elements.append(ParsedElement(name, ElementType.IMAGE, bbox, page_idx,
                            {"role": "image", "opaque_rects": image_ink.get(tuple(round(v,3) for v in bbox), [list(bbox)]), "subrole": "background" if
                             fitz.Rect(bbox).get_area() > page.rect.get_area() * 0.8 else "illustration"},
                            len(elements), element_id, name, "preserved"))
                from src.pdf_vertical import merge_vertical_columns
                elements[page_start:] = merge_vertical_columns(elements[page_start:])
                from src.pdf_paragraphs import reconstruct_paragraphs
                elements[page_start:] = reconstruct_paragraphs(elements[page_start:], page,
                    getattr(self,'source_language','auto'), getattr(self,'target_language','ko'),
                    getattr(self,'cancel_check',None) or (lambda: None))
                if not text_count and (image_count or page.get_drawings()):
                    self.review_issues.append({"code": "no_extractable_text", "page": page_idx + 1,
                        "reason": "추출 가능한 텍스트가 없습니다. 스캔·윤곽선 글자 또는 그림 전용 페이지인지 확인하세요."})
                log(f"[정보] {page_idx + 1}/{len(doc)}페이지 분석: 텍스트 {text_count}개")
            if image_dir:
                from src.image_overlay import add_image_overlays
                elements = add_image_overlays(elements, doc, Path(image_dir).parent, log, getattr(self, 'cancel_check', lambda: None),self.preserved_image_text,settings_override=getattr(self,'image_analysis_settings',None))
                recognized_pages={e.page_num+1 for e in elements if e.metadata.get('image_overlay')}
                recognized_pages.update(r['page'] for r in self.preserved_image_text if r.get('status')=='original_preserved')
                self.review_issues=[issue for issue in self.review_issues
                    if not (issue.get('code')=='no_extractable_text' and issue.get('page') in recognized_pages)]
        return elements

    def parse_to_elements(self, file_path: str, base_dir: Optional[str] = None,
                          log_callback: Optional[Callable[[str], None]] = None,
                          extract_images: bool = True) -> List[ParsedElement]:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(file_path)
        self.page_info, self.review_issues = [], []
        self.preserved_image_text = []
        if path.suffix.lower() == ".pdf":
            image_dir = str(Path(base_dir or path.parent / "outputs" / "intermediate") / "images")
            return self._parse_with_pymupdf_structured(str(path), log_callback or (lambda _: None),
                                                       image_dir if extract_images else None)
        if path.suffix.lower() == ".xlsx":
            from src.xlsx_document import read_xlsx
            elements, self.page_info, self.xlsx_warnings = read_xlsx(path, log_callback or (lambda _: None))
            return elements
        if path.suffix.lower() == ".docx":
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            doc = Document(path)
            elements = []
            for item in doc.element.body:
                if item.tag.endswith("}p"):
                    text = Paragraph(item, doc).text
                elif item.tag.endswith("}tbl"):
                    text = "\n".join(" | ".join(cell.text for cell in row.cells)
                                     for row in Table(item, doc).rows)
                else:
                    continue
                if text.strip():
                    elements.append(ParsedElement(text, ElementType.TEXT, index=len(elements),
                        element_id=f"text_{len(elements):06d}", source_content=text))
            return elements
        if path.suffix.lower() not in (".txt", ".md"):
            raise ValueError(f"지원하지 않는 파일 형식입니다: {path.suffix}")
        return self._parse_with_raw_text(str(path))
