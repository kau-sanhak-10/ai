# 일로 AI 서버

고객 대화·사진에서 접수정보를 추출하고, 문의 상황을 판단(Jev·범용 LLM·자체 모델 비교)하는 FastAPI 서버입니다.
공통 응답·오류 처리, 헬스체크와 내부 문의 분석 LangGraph 경로(DS-05)가 포함됩니다.
외부 이미지 방식 비교·매뉴얼 인덱스·예약 확정은 별도 작업입니다.

## 시작하기

Python과 패키지는 [uv](https://docs.astral.sh/uv/)로 관리합니다. uv가 `.python-version`의 Python 3.12를 자동으로 내려받으므로 Python을 따로 설치하지 않아도 됩니다.

```powershell
# uv 설치 (최초 1회) — 설치 후 터미널을 새로 여세요
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

git clone https://github.com/kau-sanhak-10/ai.git
cd ai
uv sync
Copy-Item .env.example .env
uv run uvicorn app.main:app --reload --port 8000
```

macOS·Linux는 `curl -LsSf https://astral.sh/uv/install.sh | sh`로 설치하고, `Copy-Item` 대신 `cp`를 사용하세요.

- API 문서: http://localhost:8000/docs
- 헬스체크: http://localhost:8000/health → `{"status": "UP"}`

## 기본 구성

| 위치                     | 역할                                                    |
| ------------------------ | ------------------------------------------------------- |
| `app/main.py`            | FastAPI 앱 생성·라우터 등록                             |
| `app/core/config.py`     | `.env`·환경변수 설정. API 키는 `SecretStr`로 읽음       |
| `app/common/response.py` | 백엔드와 같은 `{success, code, message, result}` 응답   |
| `app/common/errors.py`   | 오류 코드(`ErrorCode`)와 전역 예외 처리                 |
| `app/api/`               | 라우터. 새 기능은 여기에 파일을 추가하고 `main.py`에 등록 |
| `tests/`                 | pytest 테스트                                           |

## 서비스 연결 기준

| 서비스        | 로컬 주소             |
| ------------- | --------------------- |
| 프론트엔드    | http://localhost:3000 |
| 백엔드        | http://localhost:8080 |
| AI 서버(여기) | http://localhost:8000 |

- AI 서버는 Spring Boot 백엔드만 호출합니다. 프론트엔드가 직접 호출하지 않습니다.
- 고객 문의는 Bedrock 텍스트 모델과 LangGraph 규칙으로 처리합니다. 로컬에서는 AWS 프로필, 배포에서는 IAM 역할로 인증합니다.
- 사진 분석은 AI 서버에서 YOLO·OCR로 처리합니다. 기존 제공사 API 키는 비교 실험에만 사용합니다.
- 응답은 `ApiResponse.ok(result)`로 감싸 백엔드 `ApiResponse`와 같은 형식을 씁니다.
- 오류는 `raise BusinessException(ErrorCode.XXX)`로 던집니다. 공통 코드 이름·메시지는 백엔드 `CommonErrorCode`와 같습니다. AI 전용 코드는 `ErrorCode`에 추가합니다.
- 입력 검증 실패는 `INVALID_INPUT`과 함께 `result`에 `[{field, reason}]` 목록을 돌려줍니다.
- `/health`는 헬스체크용이라 `ApiResponse` 형식이 아닙니다.
- `APP_ENV=prod`에서는 `/docs`와 `/openapi.json`을 닫습니다.

## 패키지 추가

```powershell
uv add <패키지>          # 서버에서 쓰는 패키지
uv add --dev <패키지>    # 테스트·검사에만 쓰는 패키지
```

`pip install`을 쓰지 마세요. `uv add`로 추가해야 `pyproject.toml`과 `uv.lock`에 기록되고, 팀원이 `uv sync`만으로 같은 환경을 갖습니다. 두 파일은 항상 함께 커밋합니다.
모델 가중치(`*.pt`, `*.safetensors` 등)는 용량이 커서 커밋하지 않습니다. `.gitignore`에 등록되어 있습니다.

## 검사

```powershell
uv run ruff format      # 코드 서식 정리
uv run ruff check       # 린트
uv run pytest           # 테스트
```

`develop`·`main`으로 보내는 PR에서는 GitHub Actions가 같은 검사를 실행합니다.

## 팀 Git 사용 기준

- `develop`: 팀 개발 통합 브랜치, `main`: 배포 기준 브랜치입니다. 둘 다 직접 push할 수 없습니다.
- 이슈를 만든 뒤 `develop`에서 `feat/#이슈번호-설명` 형식으로 브랜치를 만들어 작업합니다.
- 커밋은 `feat:`, `fix:`, `refactor:`, `chore:`, `docs:`, `test:` 유형을 사용합니다.
- `develop` 대상으로 PR을 열고 리뷰 1명 승인 후 Squash and merge 합니다.
- `.env`, API 키, 고객 개인정보·사진은 커밋하지 않습니다.

## AI-02 대화·정보 추출·추가 질문

현재 접수정보·출처·항목별 보완 횟수와 이전 AI 질문을 포함한 대화를 한 번의 문자 분석
요청으로 전달합니다. 고객의 명시적 정정은 원문 근거로 검증하고, 사진·사장님 확인값은
자동으로 덮어쓰지 않습니다. `askCounts`는 최초 질문을 제외한 보완 횟수이며 최대 2회입니다.
모델 호출과 출력 검증에 실패하면 내부 재시도 없이 오류를 반환하고 Spring이 재시도를 관리합니다.

분석 성공·실패·시간 초과는 `app.intake.audit` 로거의 JSON으로 기록합니다. 원문·비밀키 없이
모델·프롬프트 버전, 처리시간, 사용량, 호출 수, 오류 코드만 남깁니다.
구현 범위·실행 예시·명세 차이·남은 실제 연동 검증은
[`docs/AI02_conversation.md`](docs/AI02_conversation.md)를 참고하세요.

Dev 연동과 사진 분석 설정은 [Dev 점검 절차](docs/dev_intake_check.md)와
[사진 분석 안내](docs/photo_intake.md)를 참고하세요.

AI-13의 예약 진입 조건·프론트 조회/확정 연결·중복 및 오래된 상태 처리와 검증 범위는
[예약 연결 안내](docs/AI13_booking_handoff.md)를 참고하세요.

## AI-08 처리 정보·규칙 버전 제공 (O-10·O-11·O-13)

Spring 전용 `GET /internal/v1/rules/current`와 `GET /internal/v1/rules/history`를 추가했습니다.
두 경로는 기존 `X-Internal-Key`로 인증하고 공통 `ApiResponse` 형식을 사용합니다.
명세 기준은 `docs/api-명세서.md` 1장·4.9절·5.7절입니다.
AI-08 계약 변경분은 [API 명세 패치](docs/patches/ai08-api-contract.patch)에 담았습니다.
전체 명세 원본은 별도로 관리하며, 패치는 해당 원본에 반영할 AI-08 변경분만 포함합니다.
원본에 적용할 때는 `git apply --unidiff-zero docs/patches/ai08-api-contract.patch`를 사용합니다.

- 현재 규칙 조회는 분석에 쓰는 `rules/inquiry_types.yaml`을 읽어 기존 스키마로 검증합니다.
  반환 항목은 `version`, `commitSha`, `deployedAt`, `files[{path, content}]`입니다.
- 배포 환경에서 `RULES_COMMIT_SHA`(전체 40자리 커밋 SHA)와 `RULES_DEPLOYED_AT`(시간대 포함
  ISO 8601 배포 시각)을 제공합니다. 배포 시각은 서버 시작 시각과 구분하며 응답은 `+09:00`입니다.
  두 값은 배포된 규칙 파일과 같은 배포 건의 값이어야 합니다. API가 GitHub의 파일과 대조하거나
  배포 사실을 검증하지 않으므로 실제 주입·검증 절차는 배포 담당자와 연결해야 합니다.
- 배포 정보 누락·오류 또는 규칙 파일 누락·손상은 503 `RULES_UNAVAILABLE`, `result=null`입니다.
  GitHub 최신 커밋·현재 시각·기본 규칙으로 대체하지 않습니다. 이 설정의 누락·잘못된 값이
  기존 분석·헬스체크를 막지는 않습니다. 분석 중 규칙 오류는 기존 `AI_RULES_UNAVAILABLE`을 유지합니다.
- 이력 조회는 `page=0`, `size=20` 기본값과 `page >= 0`, `1 <= size <= 100`을 검증합니다.
  `APP_ENV=dev`는 develop, `prod`는 main의 AI 저장소 커밋을 조회하고, GitHub Deployments에서
  같은 환경의 성공 기록을 연결합니다. 서버에만 `RULES_GITHUB_TOKEN`을 설정하고 대상 저장소의
  Contents·Deployments 읽기 권한을 부여합니다. 저장소 기본값은 `kau-sanhak-10/ai`이며
  `RULES_GITHUB_REPOSITORY`로 지정합니다. `APP_ENV=local`이나 토큰·배포 정보 미설정은 503입니다.
  토큰을 Spring·프론트·응답에 전달하지 않습니다.
- 변경 이력은 `rules/inquiry_types.yaml`을 변경한 커밋으로 한정합니다. 브랜치 시작 SHA를 고정해
  해당 파일의 전체 변경 페이지를 읽습니다. 여기에 현재 배포 커밋과 같은 환경에서 성공한 과거
  배포 커밋을 합쳐, 규칙 변경이 없는 배포·복구 버전도 보존합니다. 규칙을 바꾸지 않았고 성공
  배포도 없는 일반 커밋은 제외합니다. 같은 SHA는 한 번만 표시하며 커밋 시각·SHA 내림차순으로
  정렬한 뒤 공통 페이지 형식으로 반환합니다. 전체 건수도 이 범위를 기준으로 계산합니다.
  `deployed`는 해당 SHA의 성공 배포 여부이며 `isCurrent`는 실행 중인 서버의 커밋과 비교합니다.
  현재 커밋은 서버 메타데이터를 기준으로 확인하고, 다른 환경의 성공·미배포 변경·실패만 있는
  배포는 적용으로 표시하지 않습니다. 현재 배포가 브랜치 변경 목록에 없어도 별도로 조회합니다.
- HTTP 오류·권한 부족·요청 제한·응답 손상·이력 조회 실패는 503입니다. 전체 GitHub 조회가
  `RULES_GITHUB_TIMEOUT_SECONDS`(기본 10초, 30초 미만)를 공유하며 내부 재시도는 없습니다.
  외부 주소로 리다이렉트하거나 Link의 URL로 토큰을 보내지 않습니다.
  GitHub의 과거 배포 상태 보관 제한 등으로 inactive만 남고 성공 여부를 확인할 수 없으면
  미배포라고 단정하지 않고 503을 반환합니다. 부분 결과·조회 실패를 빈 목록으로 바꾸지 않습니다.
- 두 조회 경로에 POST·PUT·PATCH·DELETE를 보내면 405입니다. 규칙 내용을 바꾸지 않습니다.

분석 응답은 12/2 합의에 따라 선택 필드만 확장했습니다. 성공 결과의 `manualVersion`은 실제
사용한 매뉴얼 묶음의 불변 버전입니다. `MANUAL_VERSION`으로 설정하며, 미사용은 `null`입니다.
현재 서비스에는 실제 매뉴얼 검색이 연결되지 않아 설정만 해도 성공 응답의 버전이 생기지는 않습니다.
검색 결과를 주입해 사용한 경우에는 실제 버전이 필요하고 문서·페이지 근거는 `interpretations`에 남깁니다.

분석 실패는 기존 상태·오류 코드·`result=null`을 유지하고 같은 층에 `failure`를 추가합니다.
`failedStage`, `promptVersion`, `ruleVersion`, `manualVersion`, `modelName` 다섯 칸은 null을 허용합니다.
규칙 로드 전 실패의 규칙·단계는 null이며, 실제 모델 호출을 시도한 경우에만 모델명을 붙입니다.
실패 시 매뉴얼 버전은 설정으로 확인된 값, 미설정은 확인 불가인 null입니다.
성공 감사 로그의 매뉴얼 버전은 실제 응답과 동일하며 매뉴얼 미사용 시 null입니다.
입력 검증 400의 기존 칸별 오류 목록은 유지합니다. 실패 추적은 노드 실행 직전 요청별로 갱신하고
전체 단계 이력·고객 원문을 별도 저장하지 않습니다. Spring의 기존 `stage=DECIDE`는 변경하지 않습니다.

O-10 검토 상태·저장 구조·비식별 운영 응답은 BE-23, 운영 API 연결은 BE-24,
실제 배포·Deployments 기록·이전 검증 버전 재배포는 IF-15에서 담당합니다.
이 저장소에서는 해당 데이터를 제공하는 내부 API와 합의된 분석 계약만 구현합니다.
현재 제공 파일의 범위는 필수정보·참고정보·질문 횟수 규칙이며, 코드에 있는 모든 안전·이관 기준을
제공하는 것은 아닙니다. YAML 형식·대표 문의·안전 및 참고정보 정책을 회귀 테스트로 검증합니다.
로컬 자동 테스트는 GitHub·Bedrock 대역을 사용하며 실제 Spring 연동·배포 검증 완료를 의미하지 않습니다.

로컬 확인은 서버 프로세스에 위 배포 정보와 `INTERNAL_KEY`를 설정한 뒤 `/docs`에서
`X-Internal-Key`를 넣어 현재 규칙을 조회합니다. 메타데이터만 설정하는 것으로 실제 배포가
수행되지는 않습니다. `.env.example`의 빈 값과 기존 사용자 설정은 그대로 보존합니다.

GitHub 규약 참고: [Commits](https://docs.github.com/en/rest/commits/commits),
[Deployments](https://docs.github.com/en/rest/deployments/deployments),
[Deployment statuses](https://docs.github.com/en/rest/deployments/statuses).
