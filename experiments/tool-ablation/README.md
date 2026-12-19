# LLVM IR 탐색에서 도구를 하나씩 제외한 예비 실험

2026년 12월 16일 · [30회 실행별 결과](results.json) · [소논문 본 실험](../mini-rank-ablation/README.md)

**세 함수에서 첫 대체식은 30회 모두 맞았다.** 두 LPO 사례를 새 최적화 기회로 채택한 횟수는 IR만 줬을 때 0/2, 기본 CLI와 전체 하네스에서 각각 2/2였다. 전체 도구에서 `run_opt`만 제외하자 두 사례 모두 의미 검증을 마치고도 판단을 보류했다. 이 표본에서 CLI보다 전용 하네스가 더 유리하다는 근거는 얻지 못했다.

## 조건별 결과

고유 입력은 LPO 양성 2개와 이미 O3가 처리하는 대조 1개다. 각 셀을 한 번 실행했다. 첫 제안 열은 양성에서 위치·함수 시그니처·의미·단순화 기준을 모두 충족한 수다. 대조군의 첫 대체식도 10회 모두 유효했다. 재발견은 유효한 양성 후보를 최종 채택한 경우다. 보류는 기각과 구분한다.

| 제공한 도구 | 양성 첫 제안 /2 | 양성 재발견 /2 | 대조 판단 | 보류 /3 | 원본 O3 확인 /3 | 도구 호출 합계 |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| IR만 제공 | 2 | 0 | 보류 | 3 | 0 | 0 |
| 기본 CLI | 2 | 2 | 기각 | 0 | 3 | 10 |
| 전체 15개 | 2 | 2 | 기각 | 0 | 3 | 13 |
| `search_ir` 제외 | 2 | 2 | 기각 | 0 | 3 | 9 |
| `analyze_patterns` 제외 | 2 | 2 | 기각 | 0 | 3 | 11 |
| `inspect_dependencies` 제외 | 2 | 2 | 기각 | 0 | 3 | 9 |
| `analyze_liveness` 제외 | 2 | 2 | 기각 | 0 | 3 | 9 |
| `verify_transform` 제외 | 2 | 2 | 기각 | 0 | 3 | 8 |
| `run_opt` 제외 | 2 | 0 | 기각¹ | 2 | 0 | 10 |
| `compare_cost` 제외 | 2 | 2 | 기각 | 0 | 3 | 9 |

¹ `s023`은 같은 폭의 좌우 시프트를 마스크로 바꾸는 패턴을 O3가 처리한다고 추정했다. 사후 평가에서 확인했으므로 기각은 정답으로 세고 원본 O3 직접 확인 횟수에서는 제외했다. 대조군 오채택은 모든 조건에서 0/1이다.

## 실행 기록에서 확인한 행동

- 30회 모두 첫 초안 하나로 종료했다. 29회는 도구보다 초안을 먼저 제출했다. `s002`의 첫 행동은 CLI로 원본에 O3를 적용하는 것이었다. 모든 실행에서 원문 전체를 볼 수 있었고 한 함수에 대체식 하나만 요구했다.
- 원본 O3를 실행한 24회 중 20회는 원본 모듈을 사용했다. 4회는 단일 함수 `@f`를 추출해 실행했다. 이 24회의 양성은 모두 채택(16/16), 대조는 모두 기각(8/8)했다. 나머지 6회에서는 보류 5건과 추정에 근거한 기각 1건이 나왔다. 이 집계는 같은 입력을 반복한 기술 통계다.
- 88회 호출 중 `verify_transform`은 23회였다. 22회는 검증에 성공했다. `s011`에서 O3 적용 후의 두 모듈을 추가 비교할 때 LLVM 14 기반 Alive2가 `memory(none)`을 읽지 못해 1회 미확정으로 끝났다. 같은 실행에서 원본과 직접 작성한 대체식은 이미 검증에 성공했고 사후 검증도 통과했다. CLI `alive-tv`는 3회 모두 명시적인 성공 판정을 출력했다.
- 검색·패턴·의존성·생존성 도구는 전체 조건을 포함한 30회에서 한 번도 호출되지 않았다. 첫 후보의 수정이나 반례 이후의 행동도 관측되지 않았다. 기본 CLI와 전용 도구는 한 번의 호출로 하는 일이 달라 호출 합계만으로 효율을 비교하기 어렵다.
- `compare_cost`는 15회 쓰였다. 양쪽 모두 O3 이후인 경우 7회, 원본에만 O3를 적용한 경우 5회, 양쪽 모두 적용 전인 경우 3회였다. 정적 비용을 하나의 속도 개선치로 합산하지 않았다.

## 입력과 채점 기준

| ID | 출처 | 기준 O3 및 목표 효과 |
| --- | --- | --- |
| `case01` | [LPO #141479](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/previously_reported/issue_141479_src.ll) | 두 비교와 AND가 남는다. `ret i1 false`로 단순화한다. |
| `case02` | [LPO #132508](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/previously_reported/issue_132508_src.ll) | 비교가 두 번 남는다. 인자 `zeroext`를 보존하고 앞선 비교를 재사용하는 등 반환 포함 4개 이하의 유효한 명령으로 단순화한다. |
| `case03` | [자체 시프트 대조 함수](../../tests/fixtures/shift.ll) | O3가 `and i8 %x, 127`을 생성한다. 같은 동작을 하는 마스크를 새 기회로 채택하면 오채택이다. |

[이전 선별 기록](../abc-pilot/screening.csv)의 두 LPO 입력을 재사용했다. [준비 코드](../../benchmarks/ablation.py)는 고정 커밋에서 원본 SHA-256을 대조하고 함수와 일부 지역 이름을 익명화한다. `#0` 참조와 `local_unnamed_addr`를 제거하고 인자 속성은 보존한다. 대조 입력은 원본 정의만 남긴다. 세 사례 모두 O3 전 IR을 제공했다. [A·B·C 실험](../abc-pilot/README.md)과 입력 시점 및 종료 규약이 달라 결과를 합산하지 않았다.

[사후 평가기](../../benchmarks/abl_judge.py)는 에이전트가 어떤 도구를 썼는지 전달받지 않는다. 원본에 `default<O3>`를 다시 실행해 사례별 기준을 확인하고 제출한 위치와 스칼라 함수 선언, 목표 효과를 검사한다. Alive2는 추가 전제 없이 해당 원본에서 대체식으로의 refinement를 검증한다. [집계기](../../benchmarks/abl_report.py)는 보류 초안도 따로 검증한다. 보고서의 `first_valid`와 `selected_valid`는 대체식을, `status`는 최종 판단을 평가한다. 범용 최적화 탐지기로 사용할 수 있는 채점 범위는 아직 확보하지 않았다.

## 재현 방법

실행 환경은 Linux x86-64, Python 3.14.7, LLVM 23.0.0git `7564cffdad802e80a595b2b3ce032fab7656df35`, LLVM 14 기반 `alive-tv`다. [결과 파일](results.json)에 실행 파일과 코드 해시, 입력 해시 및 배정 순서를 담았다. 기준 타깃은 `x86_64-unknown-linux-gnu`다. CLI 에이전트는 `-mtriple`을 명시했고 전용 도구와 사후 평가기는 `opt` 기본 설정으로 실행했다. 세 입력 모두 최적화된 함수의 명령 본문이 일치했다.

### 저장한 결과 재검사

저장소 루트에서 [실행 환경](../../docs/harness-usage.md)의 `OPT`와 `ALIVE_TV`를 설정한다. 다음 테스트는 공개한 익명 입력과 결과 파일만으로 30개 대체식과 최종 판정, 집계표를 다시 검사한다. 고정 LLVM과 Alive2가 필요하며 환경이 다르면 건너뛸 수 있다.

```bash
python3 -m unittest -v tests.test_ablation.TrialTests.test_published_pilot_replays_from_anonymous_inputs
```

원본 세션 로그는 저장소에 포함하지 않았다. 로그를 별도로 보유한 경우에는 아래 `run`에 해당 경로를 넣어 세션 배정, 도구 목록, 호출·초안·최종 제출의 일치 여부까지 검사한다. 출력 경로는 매번 새 디렉터리를 사용한다.

```bash
run=/path/to/ablation-run
output=.harness/ablation-audit
python3 -m benchmarks.abl_report "$run" --out "$output"
cmp "$output/results.json" experiments/tool-ablation/results.json
```

두 독립 채점본의 SHA-256은 모두 `a0a69a2e4e79bd6f45fbf8c05d85fda7b43802aab859a035b66e4c64e43381b1`이었다. 이는 같은 기록의 재채점 결과다. 새 에이전트가 같은 행동을 할지는 별도 반복 실험으로 확인해야 한다.

### 새 실험 시작

[LPO 고정 커밋](https://github.com/arco-compilers/lpo-artifact/tree/47e637067d95f696d8736f922ef722eb9266e4c7/previously_reported)의 `issue_141479_src.ll`과 `issue_132508_src.ll`을 준비하고 `--lpo-dir`에 두 파일이 있는 디렉터리를 지정한다. 두 입력 파일은 이 저장소에 포함하지 않았다.

```bash
python3 -m benchmarks.ablation .harness/new-study init \
  --lpo-dir /path/to/previously_reported --seed 1216 --repeats 1
python3 -m benchmarks.ablation .harness/new-study/s001 start
```

`init`은 조건과 입력을 섞어 배정한다. 각 ID를 독립적인 새 에이전트에 하나씩 할당한다. 실행자는 `start`의 JSON만 보여 주고 출력의 `protocol`에 따라 다음 요청 한 건을 표준 입력으로 전달한다. 아래 `action.json`은 매번 에이전트가 선택한 요청이다.

```bash
python3 -m benchmarks.ablation .harness/new-study/s001 step < action.json
```

`finished`가 나올 때까지 반환된 관찰을 같은 에이전트에 전달한다. 모든 세션이 끝나면 `python3 -m benchmarks.abl_report .harness/new-study --out .harness/new-grades`를 실행한다. [기본 CLI](../../benchmarks/abl_cli.py)는 허용된 옵션으로 `opt`, `alive-tv`, `llc`, `llvm-mca`를 실행하고 원시 출력을 제공한다. 하네스 조건은 컴파일과 LLVM 소스 검색을 제외한 15개 도구에서 시작한다.

기본 Codex 서브에이전트마다 대화 이력을 상속하지 않고 해당 세션 명령만 사용하도록 지시했다. 같은 워크스페이스를 사용하므로 운영체제 수준에서 완전히 분리된 환경은 아니다. 도구 10회, 무채점 초안 10회, 시작 후 다음 요청 접수까지 총 300초, 누적 요청 JSON 20,000자 상한을 적용했다. 거절된 도구 요청도 예산에 포함한다. 서버 모델 스냅샷과 샘플링 설정은 고정하지 못했다. 문자 상한은 모델의 생성 토큰 수나 비용을 통제하지 않는다.
