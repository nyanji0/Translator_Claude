"""Offline paragraph regression fixtures. No scenario assets or model service."""
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import Mock

import fitz
import pytest

from src.exporter import SpatialExporter, LayoutReviewRequired
from src.models import ElementType, ParsedElement
from src.parser import DocParser
from src.pdf_paragraphs import reconstruct_paragraphs, sentence_parts
from src.source_review import with_context
from src.translation_review import apply_edits
from src.translator import OutputTokenLimitError
from src.translator_engine import TranslationEngine


def fixture(path, columns=(30,), count=4, gap=20):
    with fitz.open() as doc:
        page = doc.new_page(width=480, height=max(300, count*gap+80))
        for i in range(count):
            for x in columns:
                page.insert_text((x,45+i*gap), "静かな道を歩いて森に向かいます。", fontname="japan", fontsize=10)
        doc.save(path)
    return DocParser().parse_to_elements(str(path), extract_images=False)


def rows(count=5):
    return [ParsedElement("静かな道を歩いて森に向かいます。",ElementType.TEXT,
            (30,40+18*i,200,50+18*i), element_id=f"e{i}",
            metadata=dict(fontsize=10,flags=0,color=0,chars=[],spans=[])) for i in range(count)]


def group(items, **kwargs):
    with fitz.open() as doc:
        return reconstruct_paragraphs(items, doc.new_page(), **kwargs)


@pytest.mark.parametrize("model", ["plamo-3-translate-8b","translategemma:12b","qwen3:14b"])
def test_one_request(tmp_path, model):
    e, = fixture(tmp_path/"in.pdf")
    assert e.metadata["joint_paragraph_layout"] and len(e.metadata["member_ids"]) == 4
    assert e.metadata["source_line_count"] == 4
    engine = TranslationEngine(ollama_model=model,auto_glossary=False,glossary_dir=tmp_path/"g")
    value = "조용한 길을 따라 숲으로 향합니다. " * 4
    response = json.dumps([dict(id=e.element_id,translated=value)]) if model.startswith("qwen") else value
    engine.translator.translate = Mock(return_value=response)
    assert engine._translate_batch([e],"")[e.element_id].strip() == value.strip()
    assert engine.translator.translate.call_count == 1
    assert engine._json_region_identity(e,"")["chunk"][0] == e.metadata["paragraph_group_id"]


def test_columns(tmp_path):
    left,right = fixture(tmp_path/"cols.pdf",(30,260))
    assert left.metadata["column_id"] != right.metadata["column_id"]
    assert [left.index,right.index] == [0,1]
    assert left.bbox[2]<right.bbox[0]
    assert all(e.metadata["source_line_count"]==4 for e in (left,right))


@pytest.mark.parametrize("kind",["gap","indent","x","short","header","footer","caption","protected",
                                  "cell","vertical","list","voice","panel","rule","image","style","page"])
def test_boundary(kind):
    items = rows(7)
    b = items[3]
    if kind == "gap":
        for e in items[3:]:
            e.bbox = tuple(fitz.Rect(e.bbox)+(0,10,0,10))
    if kind == "x":
        b.bbox = (40,*b.bbox[1:])
    if kind == "indent":
        b.metadata["paragraph_start"]=True
    if kind == "short":
        items[2].bbox=(30,76,85,86)
    if kind in ("header","footer","caption"):
        b.metadata["role"]=kind
    if kind == "cell":
        b.metadata["separate_cell"]=True
    if kind == "vertical":
        b.metadata["writing_mode"]="vertical-rl"
    if kind == "protected":
        b.content="Keep this license."
    if kind == "voice":
        b.content="太郎「始めよう。」"
    if kind == "list":
        b.content="・別の項目です。"
    if kind == "style":
        b.metadata["color"]=123
    if kind == "page":
        b.page_num=1
    with fitz.open() as doc:
        page=doc.new_page()
        if kind=="panel":
            page.draw_rect((20,90,220,200))
        if kind=="rule":
            page.draw_line((20,90),(220,90))
        if kind=="image":
            items.append(ParsedElement("art",ElementType.IMAGE,(54,87,92,93),element_id="art"))
        result=reconstruct_paragraphs(items,page,"ja")
    assert not any({"e2","e3"}<=set(e.metadata.get("member_ids",[])) for e in result)


def test_chunks_and_retry(tmp_path):
    items=rows(8)
    for e in items:
        e.content="条件を満たした場合は1D6を振る。"*12
    chunks=with_context(group(items))
    assert len(chunks)==2
    assert chunks[0].metadata["paragraph_group_id"]==chunks[1].metadata["paragraph_group_id"]
    assert chunks[1].metadata["paragraph_chunk_index"]==1
    assert chunks[1].metadata["translation_context"]["before"]==chunks[0].content[-300:]
    assert max(len(e.content) for e in chunks)<=1200
    assert "".join(e.content for e in chunks)=="".join(e.content for e in items)
    assert chunks[0].bbox[3]<chunks[1].bbox[1]
    assert sentence_parts("Dr. Lee rolls 1D6... 3.5 points. Next.",True)==[
        "Dr. Lee rolls 1D6... 3.5 points.","Next."]
    engine=TranslationEngine(ollama_model="translategemma:12b",auto_glossary=False,glossary_dir=tmp_path/"g")
    engine.translator.translate=Mock(side_effect=[OutputTokenLimitError("limit"),"숲에 갑니다.","길을 걷습니다."])
    e=replace(chunks[0],content="森に行きます。道を歩きます。")
    assert engine._translate_batch([e],"")[e.element_id]=="숲에 갑니다. 길을 걷습니다."
    assert "道を歩きます。" in str(engine.translator.translate.call_args_list[1])


def test_render(tmp_path):
    source=tmp_path/"in.pdf"
    e,=fixture(source)
    out=tmp_path/"out.pdf"
    translated=replace(e,translation_status="translated",content="숲길을 따라 천천히 걸어갑니다. "*8)
    exporter=SpatialExporter(min_scale=.93)
    exporter.export_from_spatial_elements([translated],out,source_pdf=source)
    row,=exporter.last_report["regions"]
    assert row["expanded"] and row["preferred_met"] and row["fontsize"]>=9.3
    assert row["member_count"]==4
    with fitz.open(out) as doc:
        doc[0].get_pixmap(matrix=fitz.Matrix(2,2)).save(tmp_path/"sample.png")
        assert "".join(doc[0].get_text().split())=="".join(translated.content.split())
    saved=out.read_bytes()
    with pytest.raises(LayoutReviewRequired):
        exporter.export_from_spatial_elements([replace(translated,content="길"*5000)],out,source_pdf=source)
    assert out.read_bytes()==saved


def test_edit_and_stale(tmp_path):
    e,=group(rows(4))
    edits={"e0":dict(signature="stable",source=e.content,translated="직접 수정"),
           "e2":dict(signature="stable",source=e.metadata["source_lines"][2],translated="부분 수정")}
    path=tmp_path/"translation_edits.json"
    path.write_text(json.dumps(dict(edits=edits,schema_version=1)),encoding="utf8")
    result,count,stale=apply_edits(tmp_path,"stable",[e],{e.element_id:"번역"})
    assert (count,stale)==(1,1) and result[e.element_id]=="직접 수정"
    assert "e2" in json.loads(path.read_text())["edits"]


def test_many_rows_and_cancel(tmp_path):
    chunks=fixture(tmp_path/"many.pdf",count=300)
    assert sum(e.metadata["source_line_count"] for e in chunks)==300
    with pytest.raises(InterruptedError):
        group(rows(300),cancel=Mock(side_effect=InterruptedError))


@pytest.mark.parametrize("lang",["en","ja"])
def test_other_outputs_are_not_capped(lang):
    lines=rows(5)
    for e in lines:
        e.content="例文です。"*60
    e,=group(lines,target=lang)
    assert len(e.content)>1200


def test_one_block_multiple_requests(tmp_path):
    engine=TranslationEngine(ollama_model="translategemma:12b",auto_glossary=False,glossary_dir=tmp_path/"g")
    e,=group(rows(1))
    e.content="道"*650+"。"+"森"*650+"。"
    engine.translator.translate=Mock(side_effect=["길"*650+".","숲"*650+"."])
    assert engine._translate_batch([e],"")[e.element_id]=="길"*650+". "+"숲"*650+"."
    assert engine.translator.translate.call_count==2
    assert sentence_parts("森"*1300)==["森"*1300]


def test_breaks_and_protected_structures():
    items=rows(4)
    for e,text in zip(items,["《ステータス》","STR10 CON10","・新しい項目です。","・次の項目です。"]):
        e.content=text
    assert len(group(items))==4
    items=rows(4)
    for e in items:
        e.content="項目"
        e.bbox=(30,e.bbox[1],50,e.bbox[3])
    assert len(group(items))==4
    items=rows(2)
    items[0].content="This is an inter-"
    items[1].content="esting development."
    e,=group(items)
    assert e.content=="This is an interesting development."


def test_adjacent_reservations_and_docx(tmp_path):
    from docx import Document
    source=tmp_path/"pairs.pdf"
    with fitz.open() as doc:
        page=doc.new_page(width=360,height=300)
        for y in (45,65,85,105,145,165,185,205):
            page.insert_text((30,y),"静かな道を歩いて森に向かいます。",fontname="japan",fontsize=10)
        page.draw_line((20,222),(330,222))
        doc.save(source)
    elements=DocParser().parse_to_elements(str(source),extract_images=False)
    assert len(elements)==2
    values=["숲길을 따라 천천히 걸어갑니다. "*8,"마을로 돌아갑니다. "*6]
    translated=[replace(e,content=v.strip(),translation_status="translated") for e,v in zip(elements,values)]
    exporter=SpatialExporter()
    exporter.export_from_spatial_elements(translated,tmp_path/"result.pdf",source_pdf=source)
    a,b=exporter.last_report["regions"]
    assert a['bbox'][0] == b['bbox'][0]
    assert a["bbox"][3] <= b["bbox"][1] and b["bbox"][3]<222
    assert min(a["fontsize"],b["fontsize"])>=9
    assert abs(a["fontsize"]-b["fontsize"])<=.501
    engine=TranslationEngine(auto_glossary=False,glossary_dir=tmp_path/"g")
    md=tmp_path/"out.md"
    md.write_text("\n\n".join(engine.element_to_markdown(e) for e in translated),encoding="utf8")
    engine._export_review_document(tmp_path/"out.docx",source,translated,md,tmp_path)
    assert [p.text for p in Document(tmp_path/"out.docx").paragraphs if p.text]==[v.strip() for v in values]


def test_context_and_cache_identity(tmp_path):
    from src.progress_manager import ProgressManager
    e,=group(rows(1))
    engine=TranslationEngine(auto_glossary=False,glossary_dir=tmp_path/"g")
    other=replace(e,element_id="part",bbox=(30,200,200,220),metadata={**e.metadata,"paragraph_chunk_index":1})
    a,b=with_context([e,other])
    assert a.metadata["translation_context"]["after"]==b.content
    assert engine._json_region_identity(a,"")!=engine._json_region_identity(e,"")
    pm=ProgressManager(str(tmp_path),"x")
    pm.prepare_spatial_session(engine.EDIT_VERSION,"source",[[e]])
    pm.save_spatial_batch(0,"completed",{e.element_id:"번역"})
    pm.prepare_spatial_session(engine.PIPELINE_VERSION,"source",[[e]])
    assert pm.data["chunks"][0]["status"]!="completed"


def test_glossary_legacy_binding(tmp_path):
    import hashlib
    from src.glossary.loader import normalize_glossary
    engine=TranslationEngine(glossary_dir=tmp_path/"g")
    source=tmp_path/"source.pdf"
    e,=fixture(source)
    old="\n\n".join(e.metadata["source_lines"])
    saved=engine.glossary_manager.base_dir/"reviewed.json"
    saved.parent.mkdir(exist_ok=True)
    saved.write_text(json.dumps(normalize_glossary({})),encoding="utf8")
    rules=json.dumps(normalize_glossary({}),ensure_ascii=False,sort_keys=True)
    binding=dict(source_sha256="same",text_sha256=hashlib.sha256(old.encode()).hexdigest(),
                 extraction_model=engine.glossary_model,requested_name=engine.glossary_name,
                 rulebook_signature=hashlib.sha256(rules.encode()).hexdigest(),path=str(saved))
    (tmp_path/"glossary_session.json").write_text(json.dumps(binding),encoding="utf8")
    engine.glossary_extractor.extract_terms=Mock(side_effect=AssertionError("unnecessary extraction"))
    engine._prepare_glossary([e],source,"same",tmp_path,lambda message:None,check_missing=False)
    assert Path(engine.glossary_path)==saved


def test_constrained_prose_warns_without_shrinking_neighbors(tmp_path):
    source=tmp_path/"tight.pdf"
    with fitz.open() as doc:
        page=doc.new_page(width=300,height=300)
        for y in (45,105,165):
            page.insert_text((30,y),"静かな道を歩いて森に向かいます。",fontname="japan",fontsize=10)
        page.draw_line((20,92),(230,92))
        page.draw_line((20,110),(230,110))
        doc.save(source)
    els=DocParser().parse_to_elements(str(source),extract_images=False)
    assert len(els)==3
    translated=[replace(e,translation_status="translated",content="길"*(21 if i==1 else 10))
                for i,e in enumerate(els)]
    exporter=SpatialExporter()
    exporter.export_from_spatial_elements(translated,tmp_path/"result.pdf",source_pdf=source)
    a,b,c=exporter.last_report["regions"]
    assert b["preferred_met"] is False and 7<=b["fontsize"]<9
    assert min(a["fontsize"],c["fontsize"])>=9
    assert any(w["code"]=="below_preferred" for w in exporter.last_report["warnings"])


def test_remeasure_balanced_group():
    a,b=rows(2)
    for e in (a,b):
        e.metadata.update(column_id="c",_flow=("c",10))
    entries=[(e,"body","css",.7) for e in (a,b)]
    regions=[dict(element_id=e.element_id,column_id="c",preferred_met=True,
                  effective_floor=9,original_fontsize=10,fontsize=size)
             for e,size in zip((a,b),(10,9.1))]
    exporter=SpatialExporter()
    exporter._probe_fit=Mock(return_value=(1,1))
    exporter._balance_prose(entries,regions,None,"",[],None)
    assert regions[0]["fontsize"]==9.6 and entries[0][3]==1
    exporter._probe_fit.assert_called_once()


def test_wide_stat_row_does_not_absorb_heading():
    a,b=rows(2)
    a.bbox=(30,40,400,50)
    a.content="STR10 CON10 DEX10 SIZ10 HP10"
    b.content="《攻撃方法》"
    assert len(group([a,b]))==2


def parse_lines(path, lines, image=False):
    with fitz.open() as doc:
        page = doc.new_page(width=380, height=400)
        if image:
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 150, 60), False)
            pix.clear_with(110)
            page.insert_image((30, 110, 180, 170), pixmap=pix)
        for x, y, text in lines:
            page.insert_text((x, y), text, fontname="japan", fontsize=10)
        doc.save(path)
    return [e for e in DocParser().parse_to_elements(str(path), extract_images=False)
            if e.element_type==ElementType.TEXT]


@pytest.mark.parametrize("opening,closing", [("「","」"),("『","』")])
def test_open_dialogue_and_new_speaker(tmp_path,opening,closing):
    first = f"太郎{opening}森へ行こう。"
    second = f"道はまだ明るい。{closing}"
    a,b,c=parse_lines(tmp_path/"voice.pdf",[(30,70,first),(30,90,second),
        (30,110,"花子「私も行く。」"),(30,130,"「待って。」")])
    assert a.content==first+second
    assert a.metadata["prose_layout"] and a.metadata["joint_paragraph_layout"]
    assert b.content.startswith("花子") and c.content.startswith("「")


@pytest.mark.parametrize("indent",[0,10])
def test_list_layout_and_marker(tmp_path,indent):
    source=tmp_path/"list.pdf"
    a,b=parse_lines(source,[(30,70,"・森へ行きます。"),(30+indent,90,"道はまだ明るいです。"),
        (30+indent,110,"次の場所へ進みます。"),(30,130,"・次の項目です。")])
    assert a.content=="・森へ行きます。道はまだ明るいです。次の場所へ進みます。"
    assert a.metadata["prose_layout"] and a.metadata["source_line_count"]==3
    assert b.content=="・次の項目です。"
    exporter=SpatialExporter()
    translated=[replace(a,content="• 숲에 갑니다. 길은 아직 밝습니다. 다음 장소로 이동합니다.",
                        translation_status="translated"),replace(b,translation_status="translated")]
    exporter.export_from_spatial_elements(translated,tmp_path/"out.pdf",source_pdf=source)
    row,=exporter.last_report["regions"]
    assert row["preferred_floor"]==9
    assert row["fontsize"]>=9 or any(w["code"]=="below_preferred" for w in exporter.last_report["warnings"])
    with fitz.open(tmp_path/"out.pdf") as doc:
        lines=[line for block in doc[0].get_text("dict")["blocks"] for line in block.get("lines",[])
               if line["bbox"][1]<115]
        assert lines[0]["spans"][0]["text"].startswith("•")
        assert lines[1]["bbox"][0]-lines[0]["bbox"][0]==pytest.approx(indent*row["scale"],abs=.5)


def test_label_description(tmp_path):
    a,b=parse_lines(tmp_path/"label.pdf",[(30,70,"注意：森へ行きます。"),(30,90,"道はまだ明るいです。"),
                                         (30,110,"補足：夜は危険です。")])
    assert a.content=="注意：森へ行きます。道はまだ明るいです。"
    assert a.metadata["prose_layout"] and a.metadata["paragraph_grouping_reason"]=="label_continuation"
    assert b.content.startswith("補足")


def test_native_page_roles(tmp_path):
    els=parse_lines(tmp_path/"margin.pdf",[(30,20,"森の記録です。"),(30,45,"森の奥には古い家が一軒あります。"),
        (30,187,"森に残る古い家"),(30,207,"家の周囲には古い木が並んでいます。"),
        (30,350,"静かな道を歩いて森に向かいます。"),(30,380,"記録の続き"),(300,380,"12")],image=True)
    roles={e.content:e.metadata["role"] for e in els}
    assert roles["森の記録です。"]=="header"
    assert roles["記録の続き"]=="footer"
    assert roles["12"]=="page_number"
    assert roles["森に残る古い家"]=="caption"


def test_repeated_fields_and_colon_prose(tmp_path):
    values=["名前：太郎","職業：探偵","年齢：30"]
    els=parse_lines(tmp_path/"fields.pdf",[(30,70+i*20,t) for i,t in enumerate(values)]+[
        (30,160,"この場所は静かです：風の音だけが聞こえます。"),
        (30,180,"次の道を進んで森に向かいます。")])
    assert [e.content for e in els[:3]]==values
    assert all(e.metadata["paragraph_boundary_reason"]=="repeated_label_value" for e in els[:3])
    assert els[3].metadata["prose_layout"] and els[3].metadata["source_line_count"]==2


def test_single_sentence_5000_bounded_requests(tmp_path):
    engine=TranslationEngine(ollama_model="translategemma:12b",auto_glossary=False,glossary_dir=tmp_path/"g")
    text="道"*1198+"1D6"+"森"*1197+"場合は"+"川"*2598+"。"
    assert len(text)==5000
    e,=group(rows(1))
    e=replace(e,content=text,source_content=text)
    sources=[]
    def respond(prompt,**kwargs):
        piece=prompt.rsplit("\n\n\n",1)[1]
        sources.append(piece)
        return ("1D6" if "1D6" in piece else "")+("조건은 " if "場合は" in piece else "")+"가나다라마바"[len(sources)-1]*len(piece)
    engine.translator.translate=Mock(side_effect=respond)
    result=engine._translate_batch([e],"")[e.element_id]
    assert "".join(sources)==text and max(map(len,sources))<=1200
    assert result.count("1D6")==result.count("조건은")==1
    assert [part[0] for part in result.replace("1D6","").replace("조건은 ","").split()]==list("가나다라마바"[:len(sources)])
    for i,call in enumerate(engine.translator.translate.call_args_list):
        instructions=call.args[0].split("\n\n\n")[0]
        if i:
            assert sources[i-1][-300:] in instructions
        if i+1<len(sources):
            assert sources[i+1][:300] in instructions


def test_clause_split_respects_terms_and_commas():
    from src.pdf_paragraphs import bounded_clauses
    text="山"*900+"、"+"道"*1197+"長い固有名詞"+"川"*600
    parts=bounded_clauses(text,["長い固有名詞"])
    assert parts[0].endswith("、") and parts[-1].startswith("長い固有名詞")
    assert "".join(parts)==text and max(map(len,parts))<=1200


@pytest.mark.parametrize("length",[1200,5000])
def test_unpunctuated_request_count(tmp_path,length):
    engine=TranslationEngine(ollama_model="translategemma:12b",auto_glossary=False,glossary_dir=tmp_path/"g")
    e,=group(rows(1))
    e=replace(e,content="山"*length,source_content="山"*length)
    engine.translator.translate=Mock(side_effect=lambda prompt,**kw:"산"*len(prompt.rsplit("\n\n\n",1)[1]))
    translated=engine._translate_batch([e],"")[e.element_id]
    assert translated.replace(" ","")=="산"*length
    assert engine.translator.translate.call_count==(length+1199)//1200


def test_clause_limit_recovery_keeps_context(tmp_path):
    engine=TranslationEngine(ollama_model="translategemma:12b",auto_glossary=False,glossary_dir=tmp_path/"g")
    e,=group(rows(1))
    source="山"*199+"、"+"川"*200
    e=replace(e,content=source,source_content=source)
    engine.translator.translate=Mock(side_effect=[OutputTokenLimitError("limit"),"산"*199,"강"*200])
    assert engine._translate_batch([e],"")[e.element_id]=="산"*199+" "+"강"*200
    calls=engine.translator.translate.call_args_list
    assert "川"*200 in calls[1].args[0].split("\n\n\n")[0]
    assert "山"*199 in calls[2].args[0].split("\n\n\n")[0]
