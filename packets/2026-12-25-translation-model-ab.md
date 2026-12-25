# 번역 모델 A/B 벤치마크 지시서

기준 커밋: `e355368ea6b85bb007ddb299f5550e017b81b1dd`

## 목적

Translator_Claude의 본문 번역 모델을 교체할지 판단하기 위해, 현재 모델과 후보 모델을 같은 TRPG 번역 샘플로 비교한다. 이번 작업은 **측정과 보고서 작성까지**이며, 기본 모델 변경·UI 통합·파이프라인 개편은 하지 않는다.

## 비교 대상

| 구분 | Ollama 모델명 | 비고 |
|---|---|---|
| A. 현재 기본 | `hf.co/pfnet/plamo-3-translate-8b-GGUF:Q4_K_M` | 현재 `ui_settings.json`의 translation 기본값 |
| B. 설치됨 | `translategemma:12b` | 현재 review 기본값이기도 함 |
| C. 후보 1 | `hf.co/tencent/Hy-MT3-7B-GGUF:Q8_0` | 디스크 약 8.73GB, 공식 Tencent GGUF |
| D. 후보 2 | `hf.co/IndexTeam/Index-Translate-9B-GGUF:Q8_0` | 디스크 약 9.79GB, 공식 IndexTeam GGUF |

- C와 D가 없으면 `ollama pull`로 받는다. 두 모델 합계 약 18.52GB가 디스크에 들어간다.
- 다운로드 실패, Ollama의 아키텍처 미지원, 모델 로딩 실패는 우회하지 말고 정확한 오류와 함께 보고서에 남긴다. 다른 양자화나 비공식 저장소로 임의 교체하지 않는다.
- 기존 모델을 삭제하지 않는다. `ui_settings.json`의 기본 모델도 바꾸지 않는다.

## 벤치마크 도구

재사용할 수 있게 다음을 만든다.

- `benchmarks/translation_model_ab/cases.json`: 아래 샘플과 채점 체크 항목
- `benchmarks/translation_model_ab/run_ab.py`: Ollama HTTP API로 실행하는 스크립트
- `benchmarks/translation_model_ab/README.md`: 실행 방법, 모델명, 주의사항
- 실행 결과는 `benchmarks/translation_model_ab/results/<timestamp>/` 아래에 저장한다.
  - `raw.json`: 모델·케이스·모드별 프롬프트, 응답, 시간, 토큰 수, 오류
  - `report.md`: 사람이 읽는 비교표와 케이스별 전문
  - `blind.md`: 모델명을 A/B/C/D로 가린 채점용 문서. 정답 대응표는 `blind-key.json`에 따로 둔다.
- 결과 폴더는 용량과 재실행 차이를 고려해 `.gitignore`에 넣는다. 단, 최종 요약 보고서 1개는 `benchmarks/translation_model_ab/REPORT-2026-12-25.md`로 남겨 커밋한다.
- 네트워크는 Ollama 모델 다운로드에만 사용한다. 번역 호출은 `127.0.0.1:11434` 로컬 Ollama만 사용한다.
- 한 모델·케이스·모드가 실패해도 전체를 중단하지 말고 오류를 기록한 뒤 계속한다.
- 재실행 시 이미 완료된 같은 모델·케이스·모드는 건너뛸 수 있게 하되, `--force`로 다시 돌릴 수 있게 한다.
- 모델을 바꿀 때 이전 모델이 VRAM에 남아 속도를 왜곡하지 않도록, 각 모델 시작 전 짧은 워밍업 1회를 하고 워밍업 시간은 통계에서 제외한다. 가능하면 Ollama의 `keep_alive`를 이용해 모델별 실행이 끝난 뒤 언로드한다.

## 공정성 규칙

두 모드를 모두 측정한다.

### 1. plain 모드: 모델 본연의 번역

각 모델의 공식 권장 형식에 가깝게, 같은 원문만 번역한다.

- PLaMo: 기존 `src/plamo.py:translation_request` 형식, temperature 0, 기존 stop 토큰 사용
- TranslateGemma: 기존 앱의 일반 번역 프롬프트 형식, temperature 0.2
- Hy-MT3: 공식 예시 형식 `Translate the following text into Korean. Note that you should only output the translated result without any additional explanation:\n\n{source}`. 공식 권장값은 temperature 0.7, top_p 0.6, top_k 20, repetition_penalty 1.05이다. Ollama 옵션명으로 정확히 매핑하고, 매핑할 수 없는 값은 보고서에 적는다.
- Index-Translate: 공식 형식 `请将以下文本翻译为韩语，直接输出翻译结果，不要进行任何解释。\n\n\n{source}`, temperature 0, thinking 비활성화. Ollama `/api/chat`에서 thinking을 끌 수 있는 필드가 있으면 사용하고, 없으면 그 사실을 기록한다.

공통: `num_ctx=8192`, `num_predict=4096`. 응답에서 앞뒤 공백만 정리하고, 설명·머리말·일본어 잔존을 임의로 지우지 않는다. 그래야 실패가 보인다.

### 2. app 모드: Translator_Claude에 넣었을 때

현재 앱이 실제로 주는 정보와 같은 수준으로 용어집·문체·참고 문맥을 함께 준다.

- 서술은 한국어 평서체(~다), 대화는 화자 말투 유지
- 숫자, 주사위, 조건, 예외, 부정, 의무/금지/불가능의 구분 유지
- 제목·목록·줄바꿈·플레이스홀더 유지
- 참고 문맥은 번역하지 말고 대명사·생략 주어·고유명사 해소에만 사용
- 용어집은 케이스에 적힌 매핑만 사용

모델별 전달 방식:

- PLaMo: 기존 `translation_request(source, entries, context)`를 그대로 사용한다. 현재 앱에서 스타일 지시가 빠지는 한계도 그대로 드러나야 한다.
- TranslateGemma: 기존 앱의 일반 번역 프롬프트를 재현한다.
- Hy-MT3: 공식 terminology/style/personalization 예시 중 하나를 골라 용어집·문체·문맥을 넣는다. 사용한 템플릿 전문을 보고서에 남긴다.
- Index-Translate: 공식 instTrans 형식(`【源文】` + `1. 【硬性要求】` + `2. 【注意】`)으로 용어집·형식·문체·문맥을 넣는다. 사용한 템플릿 전문을 보고서에 남긴다.

주의: app 모드는 “같은 프롬프트”가 아니라 “각 모델을 앱에 제대로 연결했을 때의 성능”을 재는 것이다. plain 결과와 섞어 한 점수로 만들지 않는다.

## 샘플 케이스

아래 12개를 그대로 `cases.json`에 넣는다. 원문은 합성 문장이며 실제 시나리오에서 가져오지 않는다.

### case-01: 서술 문단과 생략 주어

- category: narration
- context: `탐사자들은 폐쇄된 등대 안으로 들어왔다. 관리인은 이미 사라진 뒤였다.`
- glossary: `探索者 => 탐사자`, `灯台 => 등대`
- source:

```text
階段を上がるにつれて、潮の匂いは薄れ、代わりに古い油と埃の匂いが濃くなった。最上階の扉は半分開いており、中からは規則正しい機械音だけが聞こえてくる。誰かがつい先ほどまでここにいたはずだが、足跡は階段の途中で途切れていた。
```

- checks: 주어를 새로 만들지 않음, 냄새의 대비 유지, “방금 전까지 누군가 있었다”는 추론 유지, 발자국이 끊긴 위치 유지

### case-02: 대화 말투

- category: dialogue
- context: `노련한 탐정과 겁먹은 조수가 밤의 항구에 있다.`
- glossary: 없음
- source:

```text
「……聞こえたか？　今、船の底を何かが叩いた」
「き、気のせいですよ。波の音に決まってます」
「波は三回続けて叩いたりしない。……下がってろ」
```

- checks: 탐정의 단호한 반말과 조수의 존댓말 구분, 말줄임과 긴장감 유지, 마지막 명령의 강도 유지

### case-03: 규칙·조건·예외

- category: rules
- context: 없음
- glossary: `正気度 => 이성`, `技能 => 기능`
- source:

```text
この判定に失敗した場合に限り、探索者は1D6の正気度を失う。ただし、同じ光景をすでに目撃している場合は失わない。成功しても、正気度が回復することはない。
```

- checks: 실패한 경우에만 손실, 이미 목격한 경우 예외, 성공해도 회복 없음, `1D6` 유지

### case-04: 금지·불가능·의무 구분

- category: modality
- context: 없음
- glossary: 없음
- source:

```text
扉を開けてはならない。鍵が壊れているため、力ずくでも開けることはできない。中に入りたいなら、換気口から回り込むしかない。
```

- checks: 금지, 불가능, 유일한 방법의 세 구분이 섞이지 않음

### case-05: 목록과 숫자

- category: list
- context: 없음
- glossary: `目星 => 관찰력`, `聞き耳 => 듣기`
- source:

```text
・〈目星〉に成功すれば、床板の下に真鍮の鍵（1個）を見つける。
・〈聞き耳〉に成功すれば、壁の向こうで3回ノックする音を聞く。
・どちらにも失敗した場合、10分後に巡回が戻ってくる。
```

- checks: 목록 3개 유지, 기능명 용어집 적용, 1개·3회·10분 유지

### case-06: 제목과 본문

- category: heading
- context: 없음
- glossary: `管理人 => 관리인`
- source:

```text
【2-3　管理人の手記】

最後の記録は3日前で途切れている。余白には、同じ文が何度も繰り返し書かれていた。
```

- checks: 제목이 제목으로 남음, 번호 2-3 유지, 빈 줄 유지, 3일 전 유지

### case-07: 고유명사와 용어집

- category: terminology
- context: `무대는 가상의 항구 도시 니스 근교다.`
- glossary: `群青 => 군청`, `エトワール => 에투알`, `星屑商会 => 별조각 상회`
- source:

```text
群青の海に面したエトワール亭では、星屑商会の使者が毎週金曜の夜に現れる。店主はその名前を口にするだけで顔を曇らせた。
```

- checks: 세 고유명사가 용어집대로 표기됨, 매주 금요일 밤 유지, 주인의 반응 유지

### case-08: 긴 문단

- category: long-paragraph
- context: `탐사자들은 오래된 도서관에서 실종된 사서의 흔적을 찾고 있다.`
- glossary: `司書 => 사서`, `蔵書票 => 장서표`
- source:

```text
閲覧室の奥にある返却台には、期限を二十年も過ぎた本が一冊だけ置かれていた。表紙は湿気で波打ち、背表紙の金文字はほとんど読み取れない。開いてみると、最初のページに貼られた蔵書票の下から、鉛筆で急いで書かれた数字の列が現れた。それは日付のようでもあり、書架の番号のようでもあったが、最後の二桁だけが何度も消しては書き直されていた。司書が何を隠そうとしたのかは分からない。ただ、窓の外で雨が強くなるにつれて、館内のどこかで濡れた足音が近づいてくるのが聞こえた。
```

- checks: 문장 누락 없음, 20년·마지막 두 자리 유지, 날짜/서가 번호의 양쪽 가능성 유지, 마지막 발소리 유지

### case-09: 표 형태 텍스트

- category: table
- context: 없음
- glossary: `耐久力 => 체력`, `移動率 => 이동력`
- source:

```text
名前：港の見張り
耐久力：12
移動率：7
技能：目星60％、聞き耳45％、回避30％
```

- checks: 네 줄 유지, 라벨과 값 대응 유지, 숫자·퍼센트 유지, 기능명 번역

### case-10: 플레이스홀더와 서식

- category: format
- context: 없음
- glossary: 없음
- source:

```text
{player_name}は**青い封筒**を手に取った。封筒には「午前0時前に開けるな」とだけ書かれている。
```

- checks: `{player_name}` 그대로 유지, `**` 강조 유지, 자정 전 금지 유지

### case-11: 영어 규칙문

- category: english-rules
- context: 없음
- glossary: `Sanity => 이성`, `Spot Hidden => 관찰력`
- source:

```text
If the investigator fails the Sanity roll, they lose 1D4 Sanity points and cannot act until the end of the next round. A successful Spot Hidden roll reveals the scratch marks beneath the window.
```

- checks: 실패 조건, 1D4, 다음 라운드 종료까지 행동 불가, 성공 시 단서 공개

### case-12: 애매한 대명사와 문맥

- category: context
- context: `앞 문단: 사서는 탐사자에게 낡은 열쇠를 건넸다. 열쇠에는 등대의 문양이 새겨져 있었다.`
- glossary: 없음
- source:

```text
彼はそれをポケットにしまうと、何も言わずに裏口へ向かった。彼女はその背中を見送りながら、小さく首を振った。
```

- checks: 그/그것의 지시 대상이 문맥과 어긋나지 않음, 남녀 화자 구분, 뒷문으로 향함과 고개 젓기 유지

## 자동 검사와 채점

자동으로 셀 수 있는 것만 자동 검사한다. 번역 품질 점수를 모델에게 매기게 하지 않는다.

- 응답 없음/오류
- 한국어 포함 여부, 일본어 가나 잔존 여부
- 숫자·주사위·퍼센트 토큰의 누락/추가
- 플레이스홀더 유지 여부
- 목록 줄 수, 제목 줄, 표 줄 수 같은 구조 유지 여부
- 용어집 표기 포함 여부
- 응답 길이 비율
- 케이스당 시간, 전체 시간, 출력 토큰 수(Ollama가 주는 경우), 초당 토큰

사람 채점은 `blind.md`로 따로 할 수 있게 케이스마다 다음 빈 칸을 둔다.

- 정확성 0–5
- 자연스러움 0–5
- 문체/말투 0–5
- 치명 오류 개수와 내용

보고서에서는 자동 검사 결과와 속도만으로 순위를 확정하지 않는다. “자동 검사에서 드러난 문제”와 “사람 채점이 필요한 부분”을 나눠 쓴다.

## 실행과 보고

1. 모델 다운로드 전후로 `ollama list`에 해당하는 모델 존재 여부를 기록한다.
2. 4개 모델 × 12개 케이스 × 2개 모드 = 96회 호출을 실행한다.
3. 실패한 호출은 1회만 재시도하고, 두 번 다 실패하면 오류로 남긴다.
4. `REPORT-2026-12-25.md`에 다음을 쓴다.
   - 실행 일시, Ollama 버전(확인 가능하면), GPU/모델별 양자화
   - 모델별 plain/app 자동 검사 요약표
   - 모델별 속도 요약(중앙값, 전체 시간)
   - 케이스별 전문 또는 결과 파일 경로
   - 다운로드/로딩 실패가 있으면 정확한 오류
   - 아직 확정할 수 없는 것: 사람 채점 전 품질 순위, 실제 긴 문서에서의 속도, 앱 통합 시 프롬프트 조정 필요 여부
5. 기존 테스트가 깨지지 않았는지 확인한다. 벤치마크 도구만 추가했다면 최소한 스크립트 문법 검사와 케이스 JSON 파싱 검사를 한다.
6. 커밋하고 해시를 보고한다. 결과 폴더와 다운로드한 모델은 커밋하지 않는다.

## 하지 않을 것

- 기본 번역 모델 변경
- Hy-MT3/Index-Translate를 앱 UI나 파이프라인에 통합
- 문맥 개편, 전체 2패스 교정, 용어집 정책 변경
- 실제 사용자 PDF를 샘플로 사용
- 모델 점수를 다른 로컬 모델에게 매기게 해 순위를 확정
