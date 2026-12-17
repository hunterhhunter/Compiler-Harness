# 1~3단계 도구 구현 계획

**첫 목표는 작은 LLVM IR에서 에이전트가 직접 연산을 찾고, 대체 IR을 제출하고, 반례를 보고 다시 조사할 수 있게 하는 것이다.** 같은 도구를 LPO Benchmark, LLVM Opt Benchmark, 모델 컴파일 결과에 차례로 적용한다.

[로드맵](development-roadmap.md)의 1~3단계 도구 18개는 [Python과 JSON 인터페이스](harness-usage.md)로 독립 호출할 수 있다. 아래는 설계 당시의 개발 순서와 기준이다. LLVM 패치 작성과 패치 후 실측은 보류한다.

[도구별 테스트와 실행 방법](../tests/README.md)에 구현 전에도 실행 가능한 기대값 검사와 하네스 구현을 대상으로 하는 계약 테스트를 구분했다.

## 도구 하나가 실행되는 방식

에이전트에게는 **이름, 용도, 입력 스키마**를 공개한다. 하네스는 각 이름을 Python 함수에 연결한다. 함수는 LLVM 분석 프로그램이나 외부 실행 파일을 호출할 수도 있고, 저장한 목록만 읽고 끝날 수도 있다. 어떤 경우든 한 번의 호출이 끝나면 결과를 에이전트에게 돌려준다.

예를 들어 [2단계의 `@example`](<2. ir search tools.md>)을 등록한 뒤 아래 두 호출을 따로 시험할 수 있다.

```python
from pathlib import Path
from harness.runtime import Runtime

rt = Runtime(".harness/example")
key = rt.register_ir(Path("tests/fixtures/example.ll").read_bytes())
hits = rt.invoke("search_ir", {"artifact_id": key, "opcode": "mul", "producer_opcode": "udiv"})
# 에이전트가 첫 결과의 피연산자를 더 조사하기로 선택한 경우
ref = hits["data"]["matches"][0]["operands"][0]["value_ref"]
uses = rt.invoke("inspect_value", {"value_ref": ref})
```

첫 응답에는 `%p`의 위치와 원문, 일치한 피연산자 번호와 `%q` 참조가 들어간다. 두 번째 응답은 `%q`를 쓰는 `%p`와 `%r`을 모두 보여 준다. 에이전트는 몫을 지울 수 없다는 점을 고려해 다른 위치를 찾거나, 이 위치에서의 대체식을 검증할 수 있다.

같은 검색을 에이전트가 요청할 때의 예시다. `ir-01` 자리에 실제 산출물 ID를 넣는다. 하네스는 `arguments`를 검사한 뒤 `search_ir(rt, **arguments)`를 호출한다.

```json
{
  "name": "search_ir",
  "arguments": {
    "artifact_id": "ir-01",
    "opcode": "mul",
    "producer_opcode": "udiv"
  }
}
```

### 제안하는 파일 배치

| 경로 | 역할 |
| --- | --- |
| `harness/registry.py` | 함수 이름·설명·입력 타입을 등록한다. 같은 타입에서 JSON 스키마를 만들고 호출 인자를 검사한다. |
| `harness/runtime.py` | `invoke(name, arguments, candidate=None)`로 등록된 함수를 한 번 실행한다. 외부 명령은 인자 배열로 전달하고 시간 제한, 종료 상태, 표준 출력·오류를 기록한다. |
| `harness/store.py` | 실행별 디렉터리에 IR 파일, 빌드와 후보 정보, 원본 로그, 실제 요청·응답을 저장한다. 호출 기록은 `calls.jsonl`에 한 줄씩 추가한다. |
| `harness/tools/{compile,search,validation}.py` | 에이전트에 공개할 2개, 10개, 6개 함수를 구현한다. 직접 호출하는 테스트와 에이전트 호출이 같은 코드를 쓴다. |
| `harness/adapters/` | 컴파일러별 입력 변환, 실행 인자 구성, 출력 수집을 맡는다. |
| `native/ir-query/` | CMake로 LLVM에 연결하는 C++ 실행 파일 하나를 만든다. JSON 요청 한 건을 받아 IR을 읽고 필요한 분석 결과만 JSON으로 반환한다. |
| `tests/` | 작은 `.ll` 입력, 함수별 단위 테스트, 실제 도구를 호출하는 통합 테스트, 두 벤치마크의 입력 준비 코드를 둔다. |

먼저 Python에서 직접 호출해 테스트한다. 에이전트 연결 시 런타임이 제공하는 도구 호출을 `invoke`로 전달하고, 결과를 같은 호출 ID로 돌려준다. 에이전트가 계속할지 종료할지 결정한다. 실행 순서를 고정하는 단계 전환 코드는 두지 않는다.

### 호출 사이에 유지할 정보

- **응답** — `status`, `data`, `diagnostics`, `call_id`를 공통으로 둔다. 긴 목록은 전체 건수와 다음 페이지를 포함한다. 일치 항목 0건, 잘못된 참조, 지원하지 않는 질의를 구분한다. 원본 로그는 `call_id`로 찾는다.
- **IR** — 모델과 데이터셋 입력 모두 내부 등록 함수를 거쳐 `artifact_id`를 받는다. 파일 해시, 출처, 생성 명령, 부모 산출물, 도구 버전, 타깃을 저장한다. 추출 또는 최적화한 결과에는 새 ID를 준다.
- **위치** — `value_ref`는 산출물과 함수 안에서 인자 번호 또는 블록·명령 순번으로 값을 식별한다. 표시 이름이 없는 값도 다시 찾을 수 있다. 사용처에는 피연산자 번호, `phi`에는 유입 간선을 붙인다. 다른 IR 버전의 참조를 섞으면 거부한다.
- **후보** — 에이전트는 도구 요청에 선택적으로 `candidate`를 붙여 원본 위치, 가설, 근거가 된 호출 ID를 남긴다. 공통 호출부가 후보 버전을 발급해 응답에 넣는다. `verify_transform`에 함수 쌍을 바로 제출해도 버전이 생긴다. 같은 버전의 검증을 반복하면 호출만 추가하고, IR이나 가정을 수정하면 부모 버전을 가리키는 새 버전을 만든다. 최종 채택·수정·보류·기각과 이유도 에이전트의 응답에서 기록한다.

## 1. 모델 컴파일

[컴파일 도구 명세](<1. compile tools.md>)에 맞춰 컴파일러별 어댑터가 동일한 빌드 목록을 작성한다. 아래 표에서 `?`는 생략할 수 있는 인자다.

| 호출 | 구현 방법 | 확인할 동작 |
| --- | --- | --- |
| `compile_model(model, compiler, entry?, inputs?)` | 어댑터가 모델 형식, 진입점, shape·dtype을 확인하고 컴파일한다. 최적화 전후 IR과 적용한 설정을 등록해 `build_id`와 산출물 참조를 반환한다. | 진입점이 모호하면 선택지를 돌려준다. 미지원 형식과 O3 적용 여부 미확인을 구분한다. |
| `list_ir_artifacts(build_id, entry?)` | 저장한 빌드 목록에서 모듈·커널 범위, 파일 경로, 함수, 진입점 대응, 추출 시점과 ID를 조회한다. | 커널 두 개를 가진 빌드를 재조회해도 컴파일 횟수는 그대로다. 근거 없는 진입점 대응은 미확인으로 남긴다. |

첫 연결 후보는 로컬 실행 파일이 있는 IREE LLVM CPU다. `--iree-hal-dump-executable-intermediates-to`로 중간 산출물을 확보하고, `.linked`와 `.optimized`의 실제 추출 지점을 확인한다. [IREE의 LLVM 디버깅 문서](https://iree.dev/developers/debugging/llvm/)는 LLVM 중간 단계 기본값을 O2로 설명한다. 파일 이름만으로 O3 적용을 판단할 수 없다. ONNX-MLIR과 XLA CPU도 같은 인터페이스로 연결할 수 있게 하되, 지원이 확인된 조합만 등록한다.

**O3의 출처를 나눈다.** 컴파일러 내부에서 LLVM 중간 단계 O3가 확인되면 해당 결과를 사용한다. 확인되지 않으면 최적화 전 IR에 고정한 `opt -passes='default<O3>' -S`를 적용하는 방안을 시험한다. 이 결과에는 별도 실행임을 표시하고 컴파일러 자체 출력과 구분한다. 양쪽 모두 확인할 수 없으면 O3 조건을 충족했다고 집계하지 않는다.

## 2. IR 검색과 후보 발굴

공통 C++ 코드에서 LLVM의 `parseIRFile`로 `.ll`과 `.bc`를 열고 함수·블록·명령을 순회한다. 표시용 IR과 위치 참조를 함께 만든다. [탐색 명세의 두 예제](<2. ir search tools.md>)를 첫 테스트 입력으로 쓴다.

| 호출 | 구현 방법 | 확인할 동작 |
| --- | --- | --- |
| `read_ir(artifact_id, function?, block?)` | 모듈에서는 함수별 블록·명령 수, 범위를 좁히면 원문과 참조를 반환한다. | 이름이 같은 지역 값이 서로 다른 함수에서 구분된다. |
| `search_ir(artifact_id, opcode?, result_type?, producer_opcode?, scope?)` | 사용 명령을 기준으로 opcode·결과 타입을 걸러낸다. 각 피연산자의 직접 정의 명령까지 따라가 일치한 슬롯을 모은다. | 다른 블록에서 정의된 값도 찾는다. `udiv → mul` 일치와 제수의 동일성 판단을 분리한다. |
| `analyze_patterns(artifact_id, scope?)` | 검색과 동일한 순회에서 opcode 쌍별로 사용 명령과 함수의 중복을 제거하고 대표 위치를 남긴다. | `and → add`는 한 건이다. 같은 조건의 검색 결과 수와 일치한다. |
| `inspect_value(value_ref)` | LLVM의 정의와 `Use` 목록을 읽어 사용 명령, 피연산자 번호, 유입 간선을 돌려준다. | `add %q, %q`의 두 사용을 구별한다. |
| `inspect_cfg(function_ref, block?)` | 선행·후속 블록, 종결 명령의 분기 조건과 간선별 `phi` 입력을 묶는다. | `join`에 들어오는 `%d`와 `%q`의 경로가 다르다. |
| `analyze_dominance(value_ref, point)` | `DominatorTree`로 명령 위치를 확인한다. `phi`는 해당 입력의 `Use`를 질의한다. | `%d`는 왼쪽 유입 간선에서 쓸 수 있지만 `join`의 반환 명령에서는 쓸 수 없다. |
| `analyze_liveness(value_ref, point)` | 사용 지점부터 CFG를 역방향으로 따라가 정의에서 멈춘다. `phi` 사용은 해당 간선에 두고, 루프에서는 새로 살아 있는 지점이 없어질 때까지 반복한다. | `%q`는 오른쪽 유입 간선에서만 살아 있다. 마지막 사용 직전·직후와 루프 역방향 간선도 시험한다. |
| `analyze_value_range(value_ref, point, signed)` | `LazyValueInfo`의 명령 위치·간선 질의를 사용한다. 비트 폭과 범위 해석을 표시하고 좁힐 수 없으면 미확정으로 반환한다. | 분기별 부호 없는 범위 0~15와 16~255를 확인한다. |
| `inspect_dependencies(root, instructions)` | 선택한 명령 집합의 경계를 넘는 정의·사용 관계와 관련 분기 조건을 수집한다. | `%q`와 `%p`만 고르면 외부 입력 `%x`, `%y`와 범위 밖 `%r` 사용을 표시한다. |
| `extract_ir(root, instructions)` | 먼저 단일 블록의 부작용 없는 정수 연산을 복제한다. 외부 입력을 인자로 받고 플래그와 원본 대응을 보존해 구조 검사 후 등록한다. | 제어 흐름이나 메모리 효과를 보존할 수 없으면 이유를 반환한다. 에이전트는 원래 함수 전체를 검증할 수 있다. |

## 3. 후보 검증과 선택

원본은 전체 함수 참조 또는 추출한 IR이다. 대체 함수는 에이전트가 작성한 IR 본문도 받을 수 있게 한다. 입력을 저장한 뒤 [검증 명세](<3. validation tools.md>)의 상태와 근거를 반환한다.

| 호출 | 구현 방법 | 확인할 동작 |
| --- | --- | --- |
| `verify_ir(ir)` | LLVM 파서와 `verifyModule`을 호출하고 진단의 입력 위치와 원인을 보존한다. | 구문 오류와 지배 관계 위반을 각각 찾는다. |
| `verify_transform(source, target, conditions?, parent?)` | 양쪽 IR과 함수 시그니처를 검사한다. 전제조건을 실제 검증 IR에 반영하고 `@src`에서 `@tgt` 방향으로 [Alive2의 `alive-tv`](https://github.com/AliveToolkit/alive2#readme)를 실행한다. | 시프트를 지운 후보의 반례를 재현하고, 마스크로 수정한 버전의 결과를 별도 보존한다. |
| `run_opt(ir, revision, passes)` | 지정한 LLVM 빌드의 `opt`로 새 IR을 만들고 명령·전후 차이·비교 범위를 반환한다. | 최초 O3 입력의 재실행과 추출 함수의 개별 패스 실행을 구분한다. 위치 대응이 불명확하면 진단을 남긴다. |
| `search_llvm_source(revision, query, scope?)` | 지정 커밋에서 `git grep`으로 구현과 회귀 테스트를 검색한다. 파일·행·주변 코드와 검색 범위를 반환한다. | 리비전 누락과 검색 결과 0건을 구분한다. |
| `generate_variants(candidate_version, changes)` | 지원하는 정수 연산에 대해 타입·상수·플래그·가정을 명시적으로 바꾼 IR 쌍을 만들고 구조 검사한다. | `i16`에서 마스크 127 유지와 32767 적용을 별개 버전으로 만들고, 각각 검증 전으로 표시한다. |
| `compare_cost(source, target, target_config)` | 같은 함수 문맥에서 남는 연산을 확인한다. 동일한 타깃·CPU·기능 설정으로 `llc`를 실행하고 비교 가능한 구간에 `llvm-mca`를 적용한다. | `%r` 때문에 남는 `udiv`를 제거 이득에 넣지 않는다. 정적 추정 범위와 분석 불가 사유를 남긴다. |

**검증 응답을 처리하는 원칙** — 검증한 함수 쌍에 대한 명시적 판정으로 `verified`와 `counterexample`을 구분한다. 입력 문제는 `invalid_ir`, 시간 초과·미지원은 사유를 붙인 `inconclusive`, 실행 실패·해석할 수 없는 출력은 `tool_error`로 기록한다. 검증기에 전달할 수 없는 조건은 미확정으로 남긴다. 검증한 가정이 원래 위치에서도 성립하는지, 기준 LLVM이 이미 처리하는지, 예상 비용이 줄어드는지는 따로 판단한다.

## 실제 개발 순서와 완료 기준

**로컬 사전 점검** — LLVM 14.0.0과 23.0.0git의 `opt -passes=verify -disable-output`으로 문서의 IR 예제 세 개를 검사했다. 두 빌드 모두 구조 검사를 통과했고 `default<O3>`는 `i8` 시프트 원본을 `and i8 %x, 127`로 바꿨다. LLVM 14용 `alive-tv`로 [검증 예제](../tests/test_alive2_oracle.py)와 [하네스 연결](../tests/test_alive2.py)을 확인했다. [실제 모델 컴파일 연동 테스트](../tests/test_model_integration.py)에서는 IREE와 LLVM 23을 사용했다.

| 순서 | 구현 단위 | 완료 기준 |
| --- | --- | --- |
| 준비 | LLVM 빌드 하나를 지정하고 CMake 설정과 실행 파일 경로를 맞춘다. 호환되는 Alive2 빌드도 확인한다. | 사용한 도구의 버전과 경로를 기록한다. 검증기 누락 시 탐색은 가능하고 검증 요청은 `tool_error`를 돌려준다. |
| 첫 실행 | 공통 호출부와 IR 등록, `read_ir`, `search_ir`, `inspect_value` | 모델 컴파일 없이 `@example`을 등록한다. 위 두 호출로 `%q`의 사용처 두 곳을 찾고 저장한 응답의 참조로 다시 열 수 있다. |
| B1 검증 | `verify_ir`, `verify_transform`을 연결한다. | 시프트 반례를 본 에이전트가 원본을 다시 조회하거나 대체 IR을 수정할 수 있다. 실제 Alive2 실행과 오류 응답을 흉내 낸 테스트를 구분한다. |
| B1 문맥 | CFG·지배 관계·의존성·추출을 연결한다. | LPO에서 기준 O3 후에도 남은 사례를 고른다. 이슈 번호와 해법을 가린 채 에이전트가 검증 후 고른 다음 호출을 기록한다. |
| B2·B3 | 생존 여부·값 범위·빈도 집계를 구현한다. | `@branch_example`의 기대값을 점검하고 LLVM Opt Benchmark의 원본 비트코드를 O3로 처리한 모듈에서 집계와 검색을 대조한다. |
| B4 | 기준 LLVM 실행, 소스 검색, 변형 생성, 비용 비교를 공개한다. | 시프트 예제에서 변환이 유효해도 기준 O3가 이미 처리한다는 근거로 기각할 수 있다. |
| C | 모델 컴파일러 하나와 산출물 목록을 연결한다. | 모델에서 선택한 커널의 ID를 첫 실행과 같은 검색 함수에 전달하고 후보에서 원래 빌드까지 추적한다. |

벤치마크 준비와 모델 컴파일에서 쓰는 O3 실행 코드는 공통 함수로 두고 B4의 `run_opt`에서 재사용한다. 개발 순서는 에이전트의 호출 순서를 제한하지 않는다.
