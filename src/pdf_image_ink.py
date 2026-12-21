"""Conservative visible image bounds from PDF soft masks (zero alpha only)."""
import fitz
import re


def image_ink_by_bbox(page):
    masks = {item[0]: item[1] for item in page.get_images(full=True)}
    result = {}
    cache = {}
    for info in page.get_image_info(xrefs=True):
        bbox = tuple(round(v, 3) for v in info['bbox'])
        fallback = [list(info['bbox'])]
        try:
            mask_id = masks.get(info.get('xref'))
            if not mask_id:
                result[bbox] = fallback
                continue
            if mask_id not in cache:
                pix = fitz.Pixmap(page.parent, mask_id)
                if pix.n != 1:
                    raise ValueError('Unsupported mask color space')
                data = pix.samples
                bands = []
                for y in range(0, pix.height, 4):
                    runs=[]
                    for row in range(y, min(y+4, pix.height)):
                        values = data[row*pix.stride:row*pix.stride+pix.width]
                        runs.extend((m.start(),m.end()) for m in re.finditer(b'[^\x00]+',values))
                    merged=[]
                    for left,right in sorted(runs):
                        if merged and left<=merged[-1][1]+2:
                            merged[-1]=(merged[-1][0],max(right,merged[-1][1]))
                        else:merged.append((left,right))
                    # Bound fragmented masks conservatively without filling normal gaps.
                    if len(merged)>64:merged=[(merged[0][0],merged[-1][1])]
                    for left,right in merged:
                        # One mask-pixel margin covers interpolation at the edge.
                        bands.append([max(0,left-1)/pix.width, max(0,y-1)/pix.height,
                                      min(pix.width,right+1)/pix.width,
                                      min(pix.height,y+5)/pix.height])
                cache[mask_id] = bands
            matrix = fitz.Matrix(info['transform'])
            boxes = [list(fitz.Rect(r)*matrix) for r in cache[mask_id]]
            # Repeated placements at identical bounds: protect their union.
            result.setdefault(bbox, []).extend(boxes)
        except (ValueError, RuntimeError, TypeError, KeyError):
            result[bbox] = fallback
    return result


def protected_rects(image):
    return [fitz.Rect(r) for r in image.metadata.get('opaque_rects', [image.bbox]) if r]
