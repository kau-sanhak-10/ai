# AI-QA-02 질문 횟수 점검

## PR #49 리뷰 4개 보완 (2026-12-17)

C-07·C-09 및 API 6.2~6.4의 기존 계약을 유지한다. 마지막 스레드의 두 지적을 포함해
다음 다섯 동작을 수정한다.

- 사장님 확인을 알린 답변에 접수 안내 문단이 붙었어도, 후속 비용 질문에는 비용 안내만
  제공한다. 마지막 문단을 고르기 전에 종료 안내를 확인한다. 종료 안내가 아닌 일반
  접수·방문정보 안내의 마지막 문단은 계속 유지한다.
- 타 설비 전용 응답에는 저장된 보일러 모델·오류코드의 설명서 안내를 붙이지 않는다.
  이후 생략된 비용 질문도 같은 타 설비 문맥을 유지한다. 보일러 요청의 설명서 안내는 유지한다.
- `보일러에서 물이 새요. 에어컨도 수리해주세요`에서 `물샘`·`누수`로 정규화한 증상을
  보존한다. 보일러 원문 구간이 현재 누수를 직접 설명하는지 확인하며, 타 설비 값과
  불확실한 진술·다른 증상에서 누수를 만들어내지 않는다.
- 작업 희망의 인용·전달·예문은 단일 작업 선택 및 모델이 제안한 확정 유형의 근거에서
  제외한다. 오류코드의 따옴표나 `'수리'로 해주세요` 같은 실제 선택은 보존한다.
- 작업 희망 원문의 띄어쓰기 경계도 확인해 `점검받고 싶어요 감사합니다`와
  `점검받고 싶어요 내일 가능할까요?`의 확정된 작업을 유지한다. 부정·조건·대상 검사는 유지한다.

변경 파일: `graph.py`(종료 뒤 비용 응답·지원 범위 밖 매뉴얼 제외),
`service_scope_rules.py`(물샘·누수의 원문 근거 검증),
`work_category_rules.py`(인용·전달 근거 제외·원문의 단어 경계),
`tests/test_pr49_feedback.py`(실제 그래프를 사용한 회귀 검증).
API 필드·타입과 예약 조건은 변경하지 않고, 외부 모델 호출을 추가하지 않는다.
실제 Bedrock·Spring DB·개발서버 연결은 검증하지 않았다.

검증: 신규 회귀 테스트 **48개**, 기존 관련 테스트를 포함한 검사 **438개 통과**.
전체 테스트 **1,472개**, Ruff 린트·포맷 검사 **119개 파일**, `git diff --check`도 통과했다.
전체 테스트는 Windows 임시 폴더 접근이 허용된 환경에서 다음 명령으로 실행했다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_pr49_feedback.py -p no:cacheprovider --tb=short
```

## 자동 예약 OFF의 상담 종료 시 접수 안내 (2026-12-16)

C-09의 다음 행동 안내에 따라, `autoBookingEnabled=false`이고 사장님 확인으로
상담을 마치는 `ESCALATE_TO_OWNER`·`COMPLETE` 응답에는 마지막 문단을 추가한다.
자동 예약 OFF 사유뿐 아니라 작업 유형 미확정·필수정보 미해결·직접 상담 요청 등에도 적용한다.

> 오른쪽 상단의 ‘접수’를 눌러 방문정보를 입력하고 예약 접수를 마무리해 주세요. 사장님이 내용을 확인한 뒤 연락드릴 거예요.

추가 질문 중이거나 자동 예약 ON인 경우에는 이 문단을 붙이지 않는다. 안전 이관은
안전 안내를 우선해 접수 문단을 붙이지 않는다. 기존 이관 행동·사유·질문 횟수·예약 가능
조건은 변경하지 않는다. 이 문구는 예약 확정 결과가 아니며 Spring의 예약 검사를 우회하지 않는다.

`app/intake/graph.py`의 공통 답변 조합에서 마지막 문단을 덧붙인다.
API 6.3의 `reply.content` 한 개에 포함하며, 별도 채팅 메시지 전송이나 프론트 변경은 없다.
기존 상담 흐름·복수 작업 확인·질문 정책 테스트의 기대 문구를 갱신하고,
자동 예약 ON/OFF와 안전·직접 상담 요청의 조합을 검증한다.

검증: 관련 테스트 **268개**, 전체 테스트 **1,417개 통과**. Ruff 린트·포맷 검사
**118개 파일**, `git diff --check`도 통과했다. 실제 개발서버·Spring 예약 화면 연결은
검증하지 않았다. 전체 테스트 실행 명령은 다음과 같다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests -p no:cacheprovider --tb=short
```

## PR #45 후속 3개 리뷰 보완 (2026-12-16)

C-07·C-09와 API 6.2~6.4의 기존 계약을 유지한다. 세 번째 스레드의 두 지적을 포함해
작업 희망 보완 경로의 네 문제를 수정한다.

- `수리하고 싶다는 건 아니에요`·`점검받고 싶은 것은 아닙니다`를 단일 작업 선택으로
  확정하지 않는다. 완결된 긍정 희망만 단일 요청으로 인식하고, 모델이 잘못 확정했어도
  고객 원문에 있는 희망의 부정을 반영해 미확인으로 돌린다.
- `온수가 끊기면`·`온수가 안 나올 때` 등 조건부 희망은 누락된 작업 유형을 보완하지 않는다.
  조건과 작업 사이에 쉼표나 명시적인 보일러 대상이 있어도 조건 검사를 유지한다.
- `파이프에서 이상한 소리가 나요, 수리하고 싶어요`는 쉼표 등 긍정 문장 구분자를
  제거한 뒤 현재 증상을 확인한다. 물음표·인용 부호는 제거하지 않는다.
- 작업 희망에 가장 가까운 절 전체가 현재 보일러 증상 또는 명시적인 보일러 대상인지
  확인한다. 앞 절의 온수 증상으로 `엘리베이터도 수리하고 싶어요`를 보일러 수리로
  확정하지 않는다. 설비 목록에 없는 이름도 같은 원칙을 적용하며, 문장 구분자가 없는
  다른 설비 대상도 보완에서 제외한다. 실제 보일러 수리·점검 희망은 유지한다.

변경 파일: `work_category_rules.py`(완결된 희망·부정·조건·가까운 대상 확인),
`symptom_rules.py`(작업 희망 보완 전용의 현재 증상 절 전체 검사),
`tests/test_pr45_work_wishes.py`(후속 세 스레드의 회귀 검증).
일반 증상 인식과 팀원이 작성한 복수 증상 병합 정책은 변경하지 않는다.

외부 API·모델 출력 필드는 변경하지 않으며, Bedrock 호출을 추가하지 않는다.
검증: 후속 리뷰 회귀 테스트 **40개**, 앞선 5개 리뷰를 포함한 전체 테스트 **1,346개 통과**.
Ruff 린트·포맷 검사 **116개 파일**, `git diff --check`도 통과했다.
전체 테스트는 Windows 임시 폴더 접근이 허용된 환경에서 다음 명령으로 실행했다.
실제 Bedrock·Spring DB·개발서버 연결 검증은 수행하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_pr45_feedback.py tests/test_pr45_work_wishes.py -p no:cacheprovider --tb=short
```

## PR #45 최초 5개 리뷰 보완 (2026-12-16)

C-07·C-09와 API 6.2~6.4의 계약을 유지한다. 외부 API·모델 출력 필드는 변경하지 않는다.

- 전체 복합 문장을 인용한 추출값은 원문 위치를 기준으로 보일러 구간과 실제로 겹치는
  근거만 남긴다. 원문 값 또는 확인 가능한 정규화 증상이 그 구간에서 뒷받침될 때만 보존한다.
  타 설비 이름이 포함된 값과 타 설비 구간에서만 확인되는 값은 계속 제외한다.
- 비동기 경로에서 타 설비로 미리 분류되더라도 텍스트 추출은 실행해 불꽃 등 모델의
  안전 신호를 반영한다. 사진 분석은 생략하며 기존 가스·저장된 안전 신호 우선 처리는 유지한다.
- `아무나 와서 봐주세요`·`안으로 들어와서 봐주세요` 등 실제 방문 요청을 유지하고,
  온수·물·전원 등 고장 대상에 붙은 `안 나와서`·`안 들어와서`만 방문 표현에서 제외한다.
- 타 설비 요청과 별개 문장에 있는 온수 등 보일러 증상을 보존한다. `에어컨 난방이 안돼요`는
  계속 지원 범위 밖으로 구분한다.
- 문장 부호가 없어도 설비 이름을 기준으로 구간을 나누어 보일러 부분만 작업 판단에 사용한다.
  `보일러 온수가 안나와서 에어컨 수리하고 싶어요`를 보일러 수리 선택으로 확정하지 않는다.
  실제로 보일러 수리를 원한다고 명시한 구간은 유지한다.

변경 파일: `service_scope_rules.py`(설비별 원문 구간·근거 축소), `graph.py`(근거 적용·비동기 추출),
`intent_rules.py`(방문 표현 문맥), `work_category_rules.py`(명시적인 보일러 작업 희망),
`tests/test_pr45_feedback.py`(5개 리뷰와 부정 사례 회귀 검증).

검증: 수정 전 5개 문제를 재현한 뒤 회귀 테스트 **26개**를 추가했다.
관련 테스트 **278개**, 전체 **1,306개 통과**, Ruff 린트·포맷 검사 **115개 파일 통과**,
`git diff --check` 통과. 비동기 그래프와 FastAPI 경로의 안전 추출·텍스트 호출 1회를 검증했다.
전체 테스트는 Windows 임시 폴더 접근이 허용된 환경에서 실행했다.
실제 Bedrock·Spring DB·개발서버 연결 검증은 수행하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_pr45_feedback.py -p no:cacheprovider --tb=short
```

## 보일러 업무 범위 안내 (2026-12-16)

C-07·C-09에 따라 작업 종류(수리·점검 등)와 작업 대상 설비를 구분한다.
`보일러 말고 에어컨 수리도 되나요?`처럼 타 설비 업무만 요청하면 다음과 같이 안내한다.

> 이 업체는 보일러 관련 점검·수리·교체만 접수할 수 있어요. 다른 설비의 수리나 설치는 지원하지 않아요.

- `ANSWER_SIDE_QUESTION`, `targetFieldKeys=[]`로 응답한다. 타 설비 요청만으로 보일러
  증상 질문을 반복하거나 예약으로 연결하지 않고, 기존 문의 상태와 보완 횟수를 유지한다.
- 명확한 에어컨·냉장고·세탁기 등은 규칙으로 구분한다. 그 밖의 대상은 기존 Bedrock
  추출 호출의 내부 `unsupportedServiceEvidence`로 판단하며 최신 메시지 ID·전체 원문을 검증한다.
  부분 인용·과거 ID·없는 인용은 판단 근거로 사용하지 않는다.
- 타 설비 요청에서는 작업 유형을 미확인으로 두고 사실·충돌 제안을 비운다. 사진 분석도
  생략한다. 이후 턴에도 해당 요청의 수리 단어나 추출값을 보일러 접수정보로 재사용하지 않는다.
- 보일러 부품·조절기·배관·난방·온수 문의는 보호한다. 복합 문의는 모델에 보일러 정보만
  추출하도록 지시하고, 명확히 분리되는 타 설비 절은 작업 판단과 사실 근거에서 제외한다.
  타 설비는 지원하지 않는다는 안내를 덧붙이고 보일러 접수는 계속한다.
- 안전 신고·명시적인 직접 상담·회신 요청은 기존 우선순위를 유지한다. 업체의 작업별
  자동 예약 허용·사진/OWNER 근거 보호·외부 호출 실패 정책도 유지한다.

외부 AnalyzeRequest·AnalyzeResult 형식은 변경하지 않았다. 내부 ModelOutput·Understanding에만
범위 근거를 추가했고 프롬프트 버전은 `intake-ai05-v7`이다. 모델 호출을 추가하지 않는다.
실제 업체의 접수 범위 자체를 LLM이 변경하거나 타 설비 업무를 제공한다고 약속하지 않는다.

변경 파일: `app/intake/service_scope_rules.py`(범위·근거·이력 구분),
`app/intake/providers.py`·`contracts.py`·`context.py`(내부 추출 계약과 프롬프트),
`app/intake/graph.py`(범위 우선 처리·사실 보호·응답), `tests/test_service_scope.py`(회귀 검증).
기존 프롬프트 버전을 검증하던 테스트 2곳도 v7로 갱신했다.

검증: 업무 범위·무관 답변·증상/작업 선택·비용·Bedrock 어댑터 관련 **216개 통과**,
앞선 증상/작업 희망 수정을 포함한 전체 테스트 **1,280개 통과**.
Ruff 린트·포맷 검사 **114개 파일**, `git diff --check`도 통과했다.
Windows 임시 폴더 접근이 허용된 환경에서 실행했으며, 실제 Bedrock 분류 정확도와
Spring·개발서버 연결은 검증하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_symptom_work_request.py tests/test_service_scope.py -p no:cacheprovider --tb=short
```

## 증상과 명시적인 작업 희망을 함께 말한 경우 (2026-12-16)

C-07·C-09에 따라 `온수가 안나와서 수리하고 싶어요`처럼 증상과 작업 희망이 함께 있으면
두 정보를 같은 턴에 사용한다. `안 나와서`·`안 들어와서`의 연결 어미를 방문 요청으로
읽지 않으며, `수리하고 싶어요`를 명시적인 단일 작업 요청에 포함한다.

- 모델이 작업 유형을 놓쳐도 단독 현재 희망 또는 구체적인 현재 증상에 이어진 점검·수리
  희망만 고객 원문으로 보완한다. 거절·과거·인용·조건부·복수 작업 선택은 이 보완에서 제외한다.
- 현재의 명시적인 단일 작업 희망은 방문 목적 질문에 대한 작업 선택으로도 인식해,
  이미 선택한 작업을 다시 묻지 않는다.
- 사진을 함께 보낸 경우 판독 정보와 증상·작업 선택을 같은 요청에서 처리한다.
- 증상 등 필수정보가 확인되고 작업이 제공·허용되며 안전 문제가 없으면 기존 예약 안내로
  진행한다. 자동 예약 OFF·안전·사람 연결·교체 대상 확인 정책과 API 형식은 유지한다.

변경 파일: `app/intake/intent_rules.py`(방문 요청 오인 방지),
`app/intake/work_category_rules.py`(현재 작업 희망 인식),
`tests/test_symptom_work_request.py`(증상·사진·비용·작업 선택 회귀 검증).

검증: 관련 테스트 **222개**, 전체 **1,230개 통과**, Ruff 린트·포맷 검사 **112개 파일 통과**,
`git diff --check` 통과. Windows 임시 폴더 접근이 허용된 환경에서 전체 테스트를 실행했다.
실제 Bedrock·Spring·개발서버 연결은 검증하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_symptom_work_request.py -p no:cacheprovider --tb=short
```

## 비용 부가질문과 상담 단계 유지 (2026-12-15)

관련 기능은 C-07·C-09이며 API 6.2·6.3의 필드와 타입은 변경하지 않는다.
비용·수리비·출장비·견적 문의에는 다음 공통 안내를 제공하고, 직전 상담 질문 또는
접수 안내를 이어간다. 금액을 추정하지 않으며 별도의 모델·매뉴얼 검색 호출은 추가하지 않는다.

> 정확한 비용은 보일러 상태와 필요한 작업을 확인한 뒤 사장님이 안내해 드려요.

| 기존 단계 | 비용 안내 뒤의 내용 |
| --- | --- |
| 증상 확인 | 아직 답하지 않은 기존 증상 질문 |
| 작업 유형 확인·점검 제안·점검/수리 확인 | 기존 질문·제안 유지 |
| 방문정보·예약 안내 | 기존 접수 버튼 안내 |
| 이미 사장님 확인을 안내함 | 비용 안내만 제공 |

- 비용만 문의한 턴은 `ANSWER_SIDE_QUESTION`, `targetFieldKeys=[]`로 반환한다.
  보완 횟수가 한도에 도달했어도 비용 문의만으로 새 이관을 만들지 않는다.
- 로컬에서 확인한 Spring `AiAnalysisStore`는 이 action으로 문의 상태를 바꾸지 않으며,
  `ASK_MORE_INFO`·`REQUEST_IMAGE`만 질문 횟수에 합산한다. 배포본 연동 검증은 별도다.
- AnalyzeRequest에는 문의 상태가 없으므로 직전 AI 안내를 재사용한다. 실제 상태는
  Spring이 유지한다. `handlerMode=OWNER`의 AI 실행 거절 계약도 유지한다.
- `수리비가 얼마예요?`를 수리 선택으로 읽지 않도록 비용 질문 절을 작업 판단에서 제외한다.
  이후의 `몰라요`·`네`는 비용 안내 뒤에 남겨 둔 기존 질문에 대한 답으로 처리한다.
- 비용과 함께 실제 증상·작업 선택이 들어오면 해당 정보는 기존 판단 흐름으로 처리하고
  비용 안내를 함께 제공한다. 이는 비용만 문의한 턴과 구분한다.
- 안전 신호·명시적인 직접 연결 요청은 비용 안내보다 우선한다. 사진·OWNER 근거의 보호와
  오류·타임아웃 정책은 유지하며, 비용 안내를 실제 견적 확정이나 연락 완료로 표현하지 않는다.

변경 파일: `app/intake/cost_rules.py`(비용 질문 분리), `app/intake/graph.py`(분기·단계별 응답),
`app/intake/unclear_rules.py`(비용 안내 뒤의 재질문 인식), `tests/test_cost_questions.py`(회귀 검증).

검증: 관련 테스트 **258개**, 전체 테스트 **1,143개 통과**. Ruff 린트·포맷 검사
(109개 Python 파일)와 `git diff --check` 통과. 전체 테스트는 Windows 임시 폴더 접근이
허용된 환경에서 실행했다. 실제 Bedrock·Spring DB·개발서버 연결은 검증하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_cost_questions.py -p no:cacheprovider --tb=short
```

## 접수와 무관한 답변 안내 (2026-12-15)

C-07·C-09에 따라 접수와 관련 없는 답변을 필수정보 미해결로 세지 않는다.
기존 텍스트 추출 호출에서 최신 발화 전체의 관련성을 함께 판단한다. 내부 속성인
`offTopicEvidence`의 메시지 ID와 전체 원문을 검증한 경우에만
"보일러 접수와 관련된 내용으로 답해주세요."와 직전 질문을 안내한다.
이전 사진 판독 안내와 같은 안내의 반복 접두어는 다시 붙이지 않는다.
예약 안내와 점검·수리 확인 질문은 안내 접두어가 붙어도 문장 끝의 원래 질문으로 인식한다.
이후의 일정 재안내, 점검·수리 확인에 대한 동의, 명시적인 단일 작업 정정 흐름을 유지한다.
무관 판정의 근거 검증 테스트는 증상이 없는 최신 발화에서 올바른 전체 인용과 잘못된
ID·부분 인용·없는 인용을 비교하고, 증상이 섞인 발화의 보호는 별도로 검증한다.

기존 `ASK_MORE_INFO`를 사용하되 `targetFieldKeys=[]`로 반환해 항목별 보완 횟수를
증가시키지 않는다. 이 사유만으로 사장님에게 이관하지 않는다. 기존 접수정보는 유지한다.
짧은 동의·모름·일정 답변, 관찰 가능한 증상, 최신 접수정보·사진을 보낸 턴은 우선 처리하고,
안전 신고·직접 상담·회신 요청은 무관 판정보다 우선한다.

외부 AnalyzeRequest·AnalyzeResult 필드는 추가하지 않았다. 모델 호출 횟수는 동일하며,
텍스트 추출 프롬프트 버전은 `intake-ai05-v6`이다. 관련성 분류의 실제 모델 정확도와
배포된 Spring의 질문 횟수 집계는 별도 실환경 확인이 필요하다.

## 작업 유형 보완 질문 문구 개선 (2026-12-14)

관련 기능은 C-07·C-09다. 증상 질문에만 적용했던 단계별 문구 선택을 일반 작업 유형 질문에도
적용한다. `askCounts.work_category` 키 생략 시 기존 최초 질문, 0이면 고장 수리와 상태 점검을
쉽게 풀어 묻는 보완 1회, 1이면 수리·점검·교체 중 가까운 것을 고르는 보완 2회 문구를 사용한다.
일반 보완 질문이 2회에 도달했는데도 미확인이면 질문을 멈추고 사장님이 작업 종류를 확인할
예정임을 안내한다.

최신 develop의 방문 목적·점검/수리 복수 요청·점검 제안 전용 문구를 우선 적용한다.
작업 유형 질문에 "몰라요"라고 답하면 점검을 제안하고, "뭐요"처럼 이해하기 어려운 답에는
앞 질문을 쉽게 다시 묻는다. 이 재질문은 `targetFieldKeys`를 비워 항목별 보완 횟수에 넣지 않는다.
정보가 먼저 확인되면 기존 예약 조건을 검사하며, 안전·직접 상담 우선 처리와 API 필드는 유지한다.
이전의 증상 문구 개선만으로 작업 유형 재질문의 문구까지 달라지는 것은 아니었다.

점검일: 2026-11-17. 관련 기능은 C-07·C-09, API 기준은 `api-명세서.md` 6.2~6.4다.
AI-QA-01과 함께 리뷰할 수 있는 AI 저장소의 보완 사항과 Spring 후속 작업을 구분한다.

## 항목별 횟수 계약

| 같은 항목에 적용된 질문 총수 | 요청의 `askCounts[field]` | 여전히 미해결인 경우 |
| --- | --- | --- |
| 0 | 키 생략 | 최초 질문 가능 |
| 1 | 0 | 보완 1회 가능 |
| 2 | 1 | 보완 2회 가능 |
| 3 | 2 | 추가 질문 중단, 필수·참고정보 기준 적용 |

- `ASK_MORE_INFO`와 `REQUEST_IMAGE`의 `targetFieldKeys`를 항목별로 합산한다. 방식이 바뀌어도
  초기화하지 않는다. 작업 유형 질문의 키는 기존 계약대로 `work_category`다.
- 동일 판단의 같은 대상 항목은 한 번만 센다. 질문 전의 키 생략과 최초 질문 후의 0을 구분한다.
- 질문 한도는 최대치다. 정보가 먼저 확인되면 남은 횟수를 채우지 않는다.
- 현재 기본 필수정보는 `symptom`이다. 예약 단계에는 작업 유형도 확인되어야 한다.
  업체별 규칙이 참고 항목을 조건부 필수로 지정했다면 해당 업무에서는 필수정보로 판단한다.
- 필수정보 미해결은 한도 후 이관한다. 참고정보만 미확인이면 미확인 상태로 남기고 진행하며,
  해당 이유만으로 사장님 확인 업무·알림을 만들지 않는다. 안전·직접 상담 우선 처리는 유지한다.

## 책임과 확인 범위

| 기준 | FastAPI·LangGraph | Spring |
| --- | --- | --- |
| 최초 질문 제외·문자/사진 합산 | 전달받은 0/1/2 기준으로 판단. 모의 저장소도 같은 의미 사용 | 적용된 질문을 DB에서 항목별 집계해 전달 |
| 실패·STALE·중복 결과 제외 | 분석 실패 시 오류 반환. 서버에 질문 횟수를 저장하지 않음 | 버전·응대 주체·중복 검사와 결과 저장을 원자적으로 수행하고 유효한 성공 질문만 집계 |
| 조기 확인 시 진행 | 최신 사실이 충분하면 질문을 중단하고 다음 행동 반환 | 최신 DB 스냅샷 전달, 확인된 결과 저장·재사용 |
| 한도 후 필수/참고 분리 | 필수 미해결 이관, 참고 미확인 유지·진행 | AI 결과에 맞게 문의 상태 적용. 참고 미확인만으로 별도 이관하지 않음 |

`SimulatedSpring`은 실제 Spring·DB가 아닌 메모리 모사다. 이 저장소의 테스트 통과는 실제
백엔드의 저장·복구·동시성·중복 방어를 검증한 결과가 아니다.

## AI 저장소에서 보완한 내용

- 사진 판독 안내가 질문 대상 없이 재촬영을 요청하던 경로를 수정했다. 고객 답변은 판독 상태만
  설명하고, 구조화된 `photoGuidance`는 보존한다. `CHECK_SCHEDULE` 중에 추가 촬영을 요구하거나,
  증상을 묻는 답변 뒤에 별도 모델명 재촬영 요청을 숨겨 덧붙이지 않는다.
- 사진 분석 완료 ID 수인 `processedPhotoIds`를 보완 질문 한도로 사용하지 않는다.
- `REQUEST_IMAGE`는 기존 응답 계약으로 유지한다. 실제 문자·사진 보완 요청은 질문 대상과 함께
  반환되어야 한다. 모의 저장소의 교차 방식 집계 테스트는 이 결과 적용 계약을 검사하며,
  현재 graph가 모든 사진 판독 실패에서 자동으로 `REQUEST_IMAGE`를 선택한다는 의미가 아니다.
- 요청 모델의 `askCounts` 설명에 키 생략/0/1/2와 집계 행동을 명시했다. JSON 필드·타입은 유지한다.
- `tests/test_ai_qa02_question_policy.py`에 횟수 경계, 필수/참고정보 분기, 항목별 교차 방식 집계,
  거부된 결과·실패 분석의 상태 보존, 조기 진행, 집계되지 않는 재촬영 요청 방지 검사를 추가했다.

## 백엔드에서 맞출 부분

2026-11-17 확인한 [backend develop의 AiAnalysisStore.java](https://github.com/kau-sanhak-10/backend/blob/develop/src/main/java/com/ilro/backend/domain/ai/service/AiAnalysisStore.java)
기준 `askCounts()`는 `counts.merge(key.asString(), 1, Integer::sum)`으로 최초 질문부터 1로 센다.
이 값은 AI의 보완 횟수 의미와 다르다. 확인한 파일의 Git blob SHA는
`1b71ea214b0821d4242e183de1b002a3a898d7de`이며, Dev 실행본과 같다는 의미는 아니다.

1. 성공 질문을 항목별로 집계할 때 최초 적용은 0, 이후 적용부터 +1로 전달한다.
   전체 질문 수를 내부에서 유지한다면 질문이 한 번 이상 있는 항목에 한해 총수에서 1을 뺀다.
   아직 질문하지 않은 항목을 임의로 0으로 채우지 않는다.
2. `ASK_MORE_INFO`·`REQUEST_IMAGE`를 함께 집계하고, 동일 판단 내 대상 키 중복은 제거한다.
3. 실패·STALE·중복 적용 기록은 횟수를 늘리지 않아야 한다. 조회한 코드는 성공 결과 필터와
   중복·버전 검사 경로가 있으므로 기존 방어를 유지하면서 저장소 통합 테스트로 확인한다.
4. 같은 문의의 최신 확인값을 다음 분석에 전달하고, 참고정보 미확인만으로 이관하지 않는다.

AI에서 임의로 입력 횟수에 1을 빼는 호환 처리는 추가하지 않는다. 올바른 보완 횟수를 보내는
백엔드나 로컬 모사에 이를 적용하면 질문 한도가 다시 어긋난다.

## Dev 합격 기준

- 같은 필수 항목이 미해결인 새 합성 문의에서 최초 질문 → 보완 1회 → 보완 2회 → 이관을 확인한다.
- 각 분석 요청의 항목 키 생략/0/1/2와 실제 저장된 질문을 대조한다. AI 호출 재시도 수와 구분한다.
- 중간에 확인된 답변을 보내면 추가 질문 없이 다음 단계로 진행하는지 확인한다.
- 문자·사진 보완을 같은 항목에서 합산하고, 중복·실패·STALE 결과가 질문을 늘리지 않는지 확인한다.
- 참고정보만 미확인인 사례는 진행하며, 판독 상태 안내가 별도 재촬영을 요청하지 않는지 확인한다.
- AI-QA-01의 정정 증상 저장·다음 턴 재사용도 같은 배포본에서 검증한다.

## 로컬 검증 기록과 함께 리뷰할 파일

2026-11-17 실제 실행: AI-QA-02 관련 테스트 **104개 통과**, AI-QA-01을 포함한 전체 테스트
**537개 통과**, 아래 Python 7개 파일의 Ruff 린트·포맷 검사와 `git diff --check` 통과.
Windows 임시 폴더 접근 제한은 이전 실행에서 확인돼, 전체 테스트는 권한이 허용된 환경에서
실행했다. 실제 Bedrock·Spring·Dev에는 연결하지 않았다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_ai_qa02_question_policy.py tests/test_ai02_conversation.py tests/test_ilro_multiturn.py tests/test_photo_vision.py tests/test_reference_conflict_policy.py -p no:cacheprovider --tb=short
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short
.\.venv\Scripts\ruff.exe check app/intake/graph.py app/intake/contracts.py app/intake/symptom_rules.py tests/test_ai_qa02_question_policy.py tests/test_photo_vision.py tests/test_ai02_conversation.py tests/test_intake_pr_feedback.py
.\.venv\Scripts\ruff.exe format --check app/intake/graph.py app/intake/contracts.py app/intake/symptom_rules.py tests/test_ai_qa02_question_policy.py tests/test_photo_vision.py tests/test_ai02_conversation.py tests/test_intake_pr_feedback.py
git diff --check
```

AI-QA-01·02를 묶어 리뷰할 파일은 다음 10개다. 커밋·push·병합·배포는 이번 작업에서 수행하지 않았다.
기존 변경이 함께 있는 파일은 diff를 검토하고, 다른 AI-01 작업·환경설정은 이번 묶음과 구분한다.

```text
app/intake/symptom_rules.py
app/intake/graph.py
app/intake/contracts.py
tests/test_intake_pr_feedback.py
tests/test_ai02_conversation.py
tests/test_photo_vision.py
tests/test_ai_qa02_question_policy.py
docs/AI02_conversation.md
docs/photo_intake.md
docs/AI_QA02_question_policy.md
```

## 배관·파이프 소음 인식과 작업 질문 (2026-12-15)

기능 C-07·C-09 및 API 6.2·6.3의 계약을 유지하면서, 명시적으로 보고한 배관·파이프
소음을 구체적인 증상으로 인정한다. 고장 원인이나 작업 유형을 소음만으로 확정하지 않는다.

- `배관에서 이상한 소리가 나요` → `배관에서 이상한 소리가 나는군요. 어떤 작업을 원하시나요? (점검, 수리 등)`
- `파이프에서 이상한 소리가 나요` → `파이프에서 이상한 소리가 나는군요. 어떤 작업을 원하시나요? (점검, 수리 등)`
- 위 안내 뒤에 줄을 바꾸어 `가능하시다면 보일러 본체(모델명 스티커)와 소리가 나는
  배관 부분 사진도 함께 보내주세요.`를 덧붙인다. 파이프를 언급했다면 사진 안내에도
  `파이프 부분`을 사용한다. 사진 제출을 필수 조건으로 추가하지 않는다.
- 모델이 증상을 생략하거나 `소음`으로 요약해도, 명시적인 현재 소음 진술은 고객 원문과
  메시지 근거를 보존한다. 부정·질문·인용·과거 보고는 이 원문 보완 규칙에서 제외한다.
- 고객이 같은 대상의 소음을 `이상한 소리가 나요` → `소음이 나요`처럼 반복하면
  충돌 없이 최신 설명과 메시지 근거로 갱신한다. OWNER·사진 출처가 섞인 값은 기존 충돌
  처리를 유지한다. 다른 대상·혼합 증상은 같은 소음의 재설명으로 간주하지 않으며,
  모순 없는 증상은 develop의 추가 증상 병합 정책에 따라 함께 보존한다. 실제 모순은 재확인한다.
- 증상과 다른 필수정보·충돌 확인을 마친 뒤, 작업 유형이 미확인인 첫 질문에만 위 문구를 쓴다.
  이후 `몰라요`에 대한 점검 제안과 재질문 문구·횟수는 기존 작업 유형 흐름을 따른다.
- 안전 신호와 사람 연결 요청은 기존 우선순위를 유지한다. 이미 작업 유형이 확인됐다면
  기존 규칙에 따라 다음 단계로 진행한다.

프론트엔드·모델 프롬프트·API 요청·응답 구조는 변경하지 않는다. 사진 전송 제안에 대한
별도 응답과 복수 증상 병합은 이번 수정에 포함하지 않는다.

검증: 사진 요청 추가 후 관련 테스트 **132개**, 기존 추적 테스트와 새 소음 테스트를 합쳐
**1,083개 통과**. 사진 없이 작업 유형만 답해도 진행하는 경우를 포함한다.
Ruff 린트·포맷 검사(107개 Python 파일)와 `git diff --check`도 통과했다.
전체 테스트는 Windows 임시 폴더 접근이 허용된 환경에서 실행했으며, 실제 Bedrock·Spring·
개발서버와의 연결은 검증하지 않았다.

PR #41 소음 동등성 리뷰 수정 후에는 같은 대상의 표현 순서를 바꾼 재설명과
OWNER·사진·다른 대상·혼합 증상 보호를 추가 검증했다. 관련 테스트 **290개**, 전체
**1,092개 통과**이며 Ruff 린트·포맷 검사와 `git diff --check`도 통과했다.

2026-12-16 develop 병합 후에는 '동등한 소음이 아님'과 '서로 모순되는 증상'을 구분하도록
테스트를 조정했다. 기존에 충돌을 기대한 세 사례는 모순 없는 증상 추가이므로, 두 설명의
보존·최신 근거·작업 유형 질문 진행을 검증한다. 정상·고장 진술이 충돌하면 재확인하는 사례를
추가했고, OWNER·사진 출처 보호 테스트는 유지했다. 운영 판단 코드는 변경하지 않았다.

검증 기준은 원격 `fix/cost-questions`의 병합 커밋 `d88e2a0`에 이번 테스트를 적용한 사본이다.
로컬 브랜치는 병합 전이므로, 기존 파일을 보존한 채
`artifacts/cost-merge-review-20261216-d88e2a0`에서 전체 테스트를 실행했다.
`python -X utf8 -m pytest -q -p no:cacheprovider --tb=short`: **1,200개 통과**,
관련 테스트 **130개 통과**, Ruff 린트·포맷 검사 **111개 파일 통과**.
실제 Bedrock·Spring·개발서버 연결 테스트와 로컬 브랜치 병합은 수행하지 않았다.

```powershell
$trackedTests = @(git ls-files 'tests/test_*.py' | Sort-Object -Unique)
& .\.venv\Scripts\python.exe -X utf8 -m pytest -q @trackedTests tests/test_pipe_noise_conversation.py -p no:cacheprovider --tb=short
```

## 증상 보완 질문 문구 개선 (2026-11-29)

기능 C-07과 API 6.2의 항목별 보완 횟수 계약을 유지하면서, 같은 증상 질문을 반복하는 문구를
단계별로 구분했다. 모델 호출을 추가하지 않고 `generate_reply`에서 `askCounts.symptom`으로 선택한다.

| 조건 | 고객 답변 문구 |
| --- | --- |
| 최초 질문: `symptom` 키 생략 | 난방, 온수, 전원 중 어떤 부분이 작동하지 않는지 알려주실 수 있을까요?<br>가능하시다면 보일러 본체(모델명 스티커)와 조절기 사진도 함께 보내주세요. |
| 보완 1회: `symptom=0` | 정확한 고장 원인은 몰라도 괜찮아요. 평소와 달라서 불편했던 점이 있었나요? |
| 보완 2회: `symptom=1` | 처음 고장이라고 느끼셨을 때 어떤 상황이었나요? 기억나는 내용 한 가지만 말씀해주세요. |
| 증상 미해결 이관: `LOW_CONFIDENCE`이고 질문 대상이 `symptom` | 지금은 증상을 확인하기 어려워 사장님 확인이 필요해요. 남겨주신 내용을 바탕으로 상담을 이어가 주세요. |

- 최초 질문 + 보완 최대 2회, 먼저 확인되면 진행하는 정책과 `nextAction`·`ruleReason`·대상 항목은 유지한다.
- 누수 작업의 최초 증상 질문은 기존 누수 전용 안내를 유지한다.
- 자동 예약 OFF·작업 유형 미확인·다른 필수정보 미해결·안전·직접 상담 등 다른 사유의 이관 문구는 유지한다.
- API 필드·타입, 모델 프롬프트, 규칙 파일과 사진 안내 정책은 변경하지 않았다.
- 모의 Spring의 저장 횟수로 최초 → 보완 1회 → 보완 2회 → 이관의 정확한 문구를 검증하고,
  다른 항목의 횟수·이관 사유와 안전·직접 상담 우선 처리가 문구 선택에 섞이지 않는지 검사한다.

변경 파일은 `app/intake/graph.py`, `tests/test_ai_qa02_question_policy.py`, 이 문서다.
로컬 검증과 실제 Dev 배포·대화 검증은 구분하며, Dev에서는 새 문의로 단계별 문구와 DB의
질문 횟수·다음 행동을 함께 확인한다.

이번 수정의 실제 검증 결과: 관련 테스트 **90개 통과**, 전체 자동 테스트 **679개 통과**,
변경 Python 2개 파일의 Ruff 린트·포맷 검사와 `git diff --check` 통과.
전체 테스트는 기존 Windows 임시 폴더 접근 제한을 피하도록 권한이 허용된 환경에서 실행했다.
실제 Bedrock·Spring DB·Dev에는 연결하지 않았다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_ai_qa02_question_policy.py tests/test_ai05_routing.py tests/test_intake_graph.py -p no:cacheprovider --tb=short
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short
.\.venv\Scripts\ruff.exe check app/intake/graph.py tests/test_ai_qa02_question_policy.py
.\.venv\Scripts\ruff.exe format --check app/intake/graph.py tests/test_ai_qa02_question_policy.py
git diff --check
```
