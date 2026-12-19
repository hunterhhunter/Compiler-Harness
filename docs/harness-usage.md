# FoldScout 사용법

[프로젝트 개요](../README.md) · [벤치마크 실행](../benchmarks/llvm_opt_mini/README.md) · [테스트](../tests/README.md)

## 구성과 호출 규약

FoldScout는 에이전트가 선택한 도구를 한 번 실행하고 결과를 기록·반환한다. 조사할 함수, 후보, 다음 도구와 종료 시점은 에이전트가 결정한다. 도구는 [모델 컴파일 2개](<1. compile tools.md>), [IR 탐색 10개](<2. ir search tools.md>), [후보 검증 6개](<3. validation tools.md>)로 구성된다. 이 분류는 호출 순서를 제한하지 않는다.

| 구성 요소 | 역할 |
| --- | --- |
| [registry.py](../harness/registry.py) | 도구 이름과 Python 함수를 연결하고 함수의 타입 정보로 입력 스키마를 생성한다. |
| [runtime.py](../harness/runtime.py) | 요청 인자를 검사하고 도구를 실행하며, 외부 명령의 시간 제한과 실행 로그를 관리한다. |
| [store.py](../harness/store.py) | IR, 빌드, 후보 버전, 요청과 응답을 실행 디렉터리에 저장한다. |
| [tools/](../harness/tools/) · [adapters/](../harness/adapters/) | 도구 구현과 컴파일러별 입력 처리·산출물 수집을 담당한다. |
| [native/ir-query/](../native/ir-query/) | LLVM으로 IR을 파싱하고 구조·정의·사용 관계와 분석 결과를 반환한다. |

`artifact_id`는 저장된 IR 한 버전을 가리킨다. `value_ref`는 그 산출물 안의 함수와 값 위치를 식별하므로 다른 함수의 같은 이름과 구별된다. 원본 위치·가설·근거를 요청의 `candidate`에 담거나 `verify_transform`을 호출하면 `candidate_version`으로 기록된다. 수정 후보는 `parent`로 이전 버전과 연결한다.

실험에서 사용하는 [에이전트 지침](agent-loop/01-system-prompt.md)은 실행 시 읽는 입력이다. [A·B·C 실행 방법](agent-loop/abc-trials.md)은 지침 제공 방식별 세션 실행과 보조 실험 재현을 설명한다.

## 실행 환경

Linux에서 Python 3.10 이상, Git, CMake, C++17 컴파일러와 LLVM 개발 파일을 사용한다. Python 패키지는 표준 라이브러리만 사용한다. 첫 IR 질의 시 [C++ 분석기](../native/ir-query)를 해당 LLVM에 맞춰 `build/`에 자동 빌드한다.

| 환경 변수 | 용도 |
| --- | --- |
| `OPT` | 기준 LLVM의 `opt`. 같은 디렉터리에서 `llvm-config`, `llvm-extract`, `llvm-dis`, `llc`, `llvm-mca`를 찾는다. 생략하면 PATH에서 `opt`, `opt-14` 순으로 찾는다. |
| `IREE_COMPILE` | 모델 컴파일에 쓰는 `iree-compile`. IREE가 출력한 LLVM IR을 읽을 수 있는 `OPT`를 지정한다. |
| `ALIVE_TV` | 변환 검증에 쓰는 `alive-tv`. IREE와 Alive2는 해당 변수를 생략하면 PATH에서 찾는다. |
| `LLVM_SOURCE` | 소스 검색에 쓸 llvm-project Git 저장소 루트. 지정한 커밋에서 검색한다. |
| `IR_QUERY` | 선택 사항으로, 이미 빌드한 호환 `ir-query` 실행 파일을 지정할 수 있다. |

## 첫 호출

저장소 루트에서 실행한다. 아래 예제에는 LLVM만 필요하며 IREE와 Alive2는 사용하지 않는다. 같은 `--root`를 지정하면 기존 산출물을 다시 연다. 기본값은 `.harness`다.

```bash
python3 -m harness --root .harness/example tools
artifact_id=$(python3 -m harness --root .harness/example register tests/fixtures/example.ll \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["artifact_id"])')
python3 -m harness --root .harness/example call read_ir "{\"artifact_id\":\"$artifact_id\"}"
python3 -m harness --root .harness/example call verify_ir '{"ir":"define i8 @identity(i8 %value) { ret i8 %value }"}'
```

`register`는 로컬 `.ll`이나 `.bc`에 산출물 ID를 부여한다. `read_ir`은 등록한 모듈의 함수 목록을 반환하고, `verify_ir`은 IR의 문법과 구조를 검사한다. 변환 전후의 의미 보존 검사는 Alive2를 사용하는 `verify_transform`으로 별도 수행한다.

## 모델 컴파일 예제

IREE를 설치하고 `IREE_COMPILE`과 출력 IR을 읽을 수 있는 `OPT`를 설정한 뒤 실행한다.

```bash
python3 -m harness --root .harness/model-example call compile_model '{"compiler":"iree","model":"examples/dense.mlir"}'
```

컴파일 결과의 `build_id`로 전체 산출물 목록을 조회한다. `o3_artifact_ids`에는 O3 실행 근거가 있는 산출물만 들어간다. `o3_source=replay`는 IREE의 링크 직후 IR에 기준 LLVM의 `default<O3>`를 별도로 적용했다는 뜻이다.

아래 예제는 에이전트가 직접 선택할 수 있는 한 가지 조사 경로다. [작은 정수 완전연결층](../examples/dense.mlir)에서 런타임 보조 함수를 제외하고 커널의 연산 쌍을 집계한다.

```python
from harness.runtime import Runtime

runtime = Runtime(".harness/model-example")
build = runtime.invoke("compile_model", {"model": "examples/dense.mlir", "compiler": "iree"})
if build["status"] != "ok":
    raise RuntimeError(build["diagnostics"])
artifact_id = build["data"]["o3_artifact_ids"][0]
module = runtime.invoke("read_ir", {"artifact_id": artifact_id})
function = next(item for item in module["data"]["functions"] if item["name"].startswith("forward_dispatch_"))
scope = {"function": function["name"]}
patterns = runtime.invoke("analyze_patterns", {"artifact_id": artifact_id, "scope": scope})
print(patterns["data"]["patterns"][:3])
```

## 에이전트 연결

`Runtime.list_tools()`에서 이름·설명·입력 스키마를 읽고 `Runtime.invoke(name, arguments, candidate=None)`로 한 번에 한 도구를 실행한다. `python3 -m harness serve`는 같은 요청과 응답을 표준 입출력에서 한 줄에 JSON 한 개씩 주고받는다. 아래 예시는 입력된 시프트 함수가 LLVM 구조 검사를 통과하는지 묻는다.

```json
{"name":"verify_ir","arguments":{"ir":"define i8 @f(i8 %x) { %r = lshr i8 %x, 1\n ret i8 %r }"}}
```

- `status`, `data`, `diagnostics`, `call_id`가 공통 응답이다. `counterexample`도 정상적으로 얻은 실험 결과다. 프로세스 종료 코드만으로 검증 성공을 판단할 수 없다.
- `verify_ir`, `verify_transform`, `run_opt`, `compare_cost`의 IR 인자에는 텍스트 또는 `{"artifact_id":"…","function":"…"}`를 준다. 함수 이름을 생략하면 해당 산출물 전체를 사용한다.
- 실행 폴더의 `calls.jsonl`에는 요청과 응답이 남는다. `logs/<call_id>/`에서 실행 명령·출력·오류를, `artifacts/`와 `builds/`에서 입력 출처를, `candidates/`와 `attempts.jsonl`에서 후보 계보와 검증 결과를 확인한다.

## 지원 범위

내장 어댑터는 IREE LLVM CPU의 `.mlir`·`.mlirbc`를 지원한다. 다른 컴파일러는 `Runtime(compilers=...)`로 연결할 수 있다. 추출은 한 블록의 부작용 없는 스칼라 정수 식, 범위 분석은 최대 64비트 정수, 비트 폭 변경은 같은 타입의 단일 블록 정수 이항식에 한정한다. Alive2에는 각 입력에서 독립 함수 하나씩을 전달한다. `compare_cost`는 단일 블록 함수의 정적 비용을 추정한다.
