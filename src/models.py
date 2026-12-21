from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, Optional

class ElementType(Enum):
    TEXT = auto()             # 일반 텍스트
    DELIMITER_PAIR = auto()   # 구분자로 나뉜 쌍 (예: CSV/TSV의 한 셀 또는 한 라인의 일부)
    TABLE_CELL = auto()       # 표의 셀
    IMAGE = auto()            # 실제 이미지 파일
    IMG_TOKEN = auto()        # 이미지 토큰 [[IMG_TOKEN_N]]
    HEADER = auto()           # 마크다운 헤더
    LIST_ITEM = auto()        # 마크다운 리스트 항목
    CODE_BLOCK = auto()       # 마크다운 코드 블록
    UNKNOWN = auto()          # 알 수 없는 타입

@dataclass
class ParsedElement:
    """번역 파이프라인에서 사용되는 구조화된 데이터 단위"""
    content: str               # 실제 번역할 내용
    element_type: ElementType  # 요소의 타입
    bbox: Optional[tuple[float, float, float, float]] = None # PDF points: (x0, y0, x1, y1), unrotated
    page_num: int = 0          # 페이지 번호
    metadata: Dict[str, Any] = field(default_factory=dict) # 구조적 메타데이터 (예: {'col': 1, 'row': 5, 'delimiter': '\t'})
    index: int = 0             # 원본에서의 순서 (정렬 및 재구성용)
    element_id: str = ""
    source_content: Optional[str] = None
    translation_status: str = "pending"

    def __post_init__(self):
        # 타입이 Enum이 아닌 경우를 대비한 안전장치
        if not isinstance(self.element_type, ElementType):
            self.element_type = ElementType.UNKNOWN
