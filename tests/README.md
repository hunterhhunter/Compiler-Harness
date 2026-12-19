# LLVM 하네스 테스트

[컴파일](<../docs/1. compile tools.md>), [탐색](<../docs/2. ir search tools.md>), [검증](<../docs/3. validation tools.md>) 도구 18개의 호출 규약과 실행 결과를 검사한다. [실행 환경](../docs/harness-usage.md)을 설정한 뒤 하네스를 통해 실행한 결과와 외부 도구를 직접 실행한 결과를 구분해 확인한다.

## 실행

저장소 루트에서 Python 3.10 이상의 표준 `unittest`로 실행한다. 테스트는 임시 디렉터리에만 빌드 산출물과 호출 기록을 만든다.

| 환경 변수 | 사용하는 도구 |
| --- | --- |
| `OPT` | 기준 LLVM의 `opt` 경로. 생략하면 PATH의 `opt`, `opt-14` 순서로 찾는다. 같은 빌드의 `llvm-config`, `clang`, `llc`, `llvm-mca`를 사용한다. |
| `CXX` | LLVM 헤더와 라이브러리를 사용해 [분석 테스트](llvm_analysis.cpp)를 빌드한다. 기본값은 `c++`다. |
| `IREE_COMPILE` | `iree-compile` 경로. PATH에도 없으면 IREE 직접 검사가 실패한다. 생성한 IR을 읽을 수 있는 LLVM을 지정한다. |
| `ALIVE_TV` | `alive-tv` 경로. PATH에도 없으면 실제 검증기를 쓰는 테스트가 건너뛰어지므로 전체 검사에서는 경로를 지정한다. |

**먼저 기대값을 검증한다.** 아래 명령은 하네스 없이 실행할 수 있다. 작은 텐서 덧셈의 IREE 컴파일, LLVM 파싱·분석·O3·정적 비용, 시프트 전수 검사, Alive2의 방향별 판정을 확인한다. IREE와 Alive2의 LLVM 빌드는 다를 수 있다. Alive2에는 독립된 정수 함수만 전달한다.

```bash
python3 -m unittest discover -s tests -t . -p 'test_*oracle.py' -v
```

**도구별 호출 규약을 검사한다.** 예를 들어 검색과 사용처 조회만 시험하려면 아래처럼 실행한다.

```bash
python3 -m unittest -v tests.test_search.SearchTests.test_search_ir_level_three_matches_direct_producers_only
```

**전체 검사**에는 실제 하네스와 IREE·LLVM·Alive2의 연동 검사가 포함된다. 실행 결과에 건너뛴 검사가 있는지 확인한다. 실패 지점 하나만 확인하려면 명령에 `-f`를 추가한다.

```bash
python3 -m unittest discover -s tests -t . -v
```

[지침](test_guidance.py), [실행 루프](test_agent.py), [파일럿 집계](test_pilot.py)를 따로 검사할 수 있다. 실제 모델 에이전트와 진행한 18회 파일럿 기록은 [결과 문서](../experiments/abc-pilot/README.md)에 있다.

```bash
python3 -m unittest tests.test_guidance tests.test_agent tests.test_pilot -v
```

[도구별 비교 실험](../experiments/tool-ablation/README.md)은 [기본 CLI](test_abl_cli.py), [사후 평가기](test_abl_judge.py), [도구 배정 및 실행 기록 검사](test_ablation.py)를 함께 검사한다. 고정 LLVM과 Alive2를 쓸 때는 저장한 30개 대체식과 최종 판단도 재검증한다.

```bash
python3 -m unittest -v tests.test_abl_cli tests.test_abl_judge tests.test_ablation
```

[토큰 집계](test_mini_tokens.py)와 [재현 결과 저장](test_release_outputs.py)은 외부 도구 없이 검사한다. 공개된 120개 세션의 합계, 캐시·추론 토큰의 중복 합산 방지, 기존 결과 덮어쓰기 거부를 확인한다. 추출기 실행은 이 단위 테스트에서 대역으로 대체한다.

```bash
python3 -m unittest -v tests.test_mini_tokens tests.test_release_outputs
```

## 도구별 검사 범위

| 테스트 | 도구 | 검출하려는 오류 |
| --- | --- | --- |
| [컴파일](test_compile.py) | `compile_model`, `list_ir_artifacts` | 임의 진입점 선택, 코드 생성 O3와 중간 단계 O3 혼동, 별도 O3 실행의 출처 유실, 재조회 시 재컴파일, 기존 빌드 덮어쓰기 |
| [탐색](test_search.py) | `read_ir`, `search_ir`, `analyze_patterns`, `inspect_value` | 같은 이름의 지역 값 충돌, 간접 의존 오탐, 중복 피연산자 과다 집계, 페이지 누락, 텍스트와 비트코드의 검색 차이 |
| [제어 흐름](test_analysis.py) | `inspect_cfg`, `analyze_dominance`, `analyze_liveness`, `analyze_value_range` | `phi` 유입 간선 혼동, 루프 생존 정보 유실, 분기 가정의 범위 확대, 정수 부호와 경계 오류 |
| [추출](test_analysis.py) | `inspect_dependencies`, `extract_ir` | 외부 사용처·전제조건·플래그 유실, 다른 함수의 명령 혼입, 부작용을 무시한 추출 |
| [검증](test_validation.py), [실제 Alive2 연결](test_alive2.py) | `verify_ir`, `verify_transform`, `generate_variants` | 파싱과 구조 오류 혼동, 검증 방향 역전, 미지원 조건 누락, 반례·시간 초과를 검증 성공으로 오인, 수정본의 기존 증명 재사용 |
| [기준 LLVM과 비용](test_validation.py) | `run_opt`, `search_llvm_source`, `compare_cost` | 지정 리비전과 작업 트리 혼동, 패스 임의 대체, 다른 사용처에 남는 연산을 이득에 포함, 원본·후보 비용 뒤바뀜 |
| [공통 호출부](test_runtime.py) | 등록된 18개 도구와 실행 기록 | 잘못된 인자 수용, 피드백 후 재탐색 차단, 기록에서 실제 응답·후보 근거 누락 |
| [세션](test_session.py), [IREE 연동](test_model_integration.py) | JSON 호출, 저장한 산출물, 실제 모델 컴파일과 검색 | 재시작 후 참조 유실, 캐시 오염, 잘못된 진입점과 O3 산출물 선택 |

## 테스트 인터페이스

- [support.py](support.py)의 `make_runtime`에서 `Runtime(root=임시경로, **config)`를 만든다. `register_ir(str | bytes)`는 산출물 ID를, `list_tools()`는 이름·설명·입력 스키마 목록을 돌려준다.
- `invoke(name, arguments, candidate=None)`는 JSON으로 표현 가능한 `status`, `data`, `diagnostics`, `call_id`를 반환한다. 같은 요청을 반복해도 호출 ID는 고유하다. `calls.jsonl`의 각 행은 실제 `request`와 `response`를 포함한다.
- `ok`는 일반 도구의 정상 응답이다. `invalid_input`, `needs_input`, `unsupported`로 잘못된 참조, 입력 보완, 미지원 기능을 구분한다. 의미 검증은 [검증 명세](<../docs/3. validation tools.md>)의 다섯 상태를 사용한다.
- 컴파일 테스트는 `compilers`에 기록용 어댑터를 주입한다. 검증 테스트는 `alive_tv`와 `timeout_s`로 외부 프로세스의 출력을 제어한다. 두 경우 모두 하네스가 반환할 값을 테스트가 대신 만들지 않는다. 실제 도구와 비교하는 검사는 별도로 실행한다.
- 기준 실행 파일은 `llvm_bin`과 `revision`, 소스 검색은 `llvm_source`로 지정한다. 테스트용 Git 이력은 임시 저장소에서 만든다.

작은 합성 입력은 [fixtures](fixtures)에 있다. 벤치마크 테스트는 실행 규약과 채점기를 검사하며 실제 모델 에이전트를 호출하지 않는다. 저장된 실험 결과를 재검증하는 테스트는 해당 입력과 고정된 LLVM·Alive2 환경을 요구한다.
