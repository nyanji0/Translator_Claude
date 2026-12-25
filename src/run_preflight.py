"""Local-only run preparation: choose compatible roles before expensive parsing."""
from pathlib import Path
import tempfile
from src.plamo import is_plamo


def instruction_model(name):
    value=name.lower()
    return not (is_plamo(name) or 'translategemma' in value or
                any(x in value for x in ('embed','rerank','-vl','vision','llava','hy-mt','index-translate')))


def plan_models(installed, requested, automatic=True, needs_glossary=True, needs_image=False):
    installed=list(dict.fromkeys(installed))
    errors=[];changes=[];plan=dict(requested)
    if not installed:raise ValueError('Ollama에 연결할 수 없거나 설치된 모델이 없습니다. Ollama를 실행하고 모델을 설치해 주세요.')
    if plan.get('translation') not in installed:errors.append('본문 번역 모델이 설치되어 있지 않습니다.')
    candidates=[m for m in installed if instruction_model(m)]
    candidates.sort(key=lambda m:(next((i for i,k in enumerate(('qwen3:14b','qwen3:','qwen2.5:','gpt-oss:','gemma3:','llama3')) if k in m.lower()),99),m))
    for role in ('glossary','review'):
        if role=='glossary' and not needs_glossary:continue
        current=plan.get(role,'')
        if current in installed and instruction_model(current):continue
        if automatic and candidates:
            plan[role]=candidates[0];changes.append(f'{role}: {current or "미선택"} → {plan[role]}')
        else:errors.append(f'{role}: 용어 추출·검수에 사용할 지시 수행 모델을 선택하세요. 설치 예: qwen3:14b')
    if needs_image:
        vision=[m for m in installed if any(x in m.lower() for x in ('qwen3-vl','qwen2.5vl','qwen2.5-vl','llava','gemma3:'))]
        if plan.get('image') not in vision:
            if automatic and vision:
                old=plan.get('image','');plan['image']=vision[0];changes.append(f'image: {old} → {plan["image"]}')
            else:errors.append('이미지 분석 모델이 없습니다. qwen3-vl:8b를 설치하거나 설정에서 이미지 분석을 끄세요.')
    if errors:raise ValueError('\n'.join(errors))
    return plan,changes


def check_files(source, output, glossary=None, rulebook=None):
    errors=[]
    source=Path(source)
    try:
        with source.open('rb') as stream:stream.read(1)
    except OSError as exc:errors.append(f'원본 파일을 읽을 수 없습니다: {source} ({exc})')
    if source.suffix.lower() not in ('.pdf','.docx','.txt','.md','.xlsx'):
        errors.append('지원하는 파일은 PDF, DOCX, TXT, MD, XLSX입니다.')
    from src.glossary.loader import GlossaryLoader
    for label,path in (('용어집',glossary),('공통 용어집',rulebook)):
        if path:
            try:GlossaryLoader().load(path)
            except (OSError,ValueError,TypeError) as exc:errors.append(f'{label} 확인 필요: {exc}')
    try:
        Path(output).mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryFile(dir=output) as stream:stream.write(b'check')
    except OSError as exc:errors.append(f'저장 폴더에 기록할 수 없습니다: {output} ({exc})')
    if errors:raise ValueError('\n'.join(errors))
