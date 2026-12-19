# 함수 선택 순위와 도구 제거 실험

2026년 12월 17일 · [결과표](summary.csv) · [문제별 순위·시간](by-task.csv) · [적중 여부가 바뀐 사례](paired-changes.csv)

LLVM-Opt-Mini 20개 모듈에서 한 모듈당 한 번씩 측정했다. **IR 단독이 목표 함수를 1순위로 가장 자주 선택했다.** 전체 하네스는 20개 모두에서 목표 함수를 상위 3위 안에 포함했지만 1순위에 둔 사례는 IR 단독보다 3개 적었다.

| 제공 환경 | Top-1 | Top-3 | 평균 실행 시간 |
|---|---:|---:|---:|
| IR 단독 | 16/20 (80%) | 19/20 (95%) | 27.4초 |
| 기본 LLVM CLI | 14/20 (70%) | 20/20 (100%) | 99.5초 |
| 전체 하네스 | 13/20 (65%) | 20/20 (100%) | 94.7초 |
| 전체에서 `run_opt` 제외 | 13/20 (65%) | 19/20 (95%) | 87.2초 |
| 전체에서 `verify_transform` 제외 | 14/20 (70%) | 18/20 (90%) | 63.4초 |
| 전체에서 `compare_cost` 제외 | 11/20 (55%) | 20/20 (100%) | 83.7초 |

## 개별 도구를 제외했을 때

전체 하네스와 각 도구 제거 조건을 같은 모듈끼리 비교했다. 표에는 목표 함수를 1위로 고른 사례의 변화를 정리했다. 시간 차이는 반올림하기 전의 평균으로 계산했다.

| 제외 도구 | 제외 후 새로 Top-1에 든 문제 | 제외 후 Top-1에서 빠진 문제 | Top-1 차이 | Top-3 차이 | 평균 시간 차이 |
|---|---|---|---:|---:|---:|
| `run_opt` | IC-006, VC-004 | IC-012, VC-001 | 0%p | −5%p | −7.5초 |
| `verify_transform` | IC-002, VC-006 | VC-001 | +5%p | −10%p | −31.3초 |
| `compare_cost` | VC-004, VC-006 | IC-005, IC-009, IC-012, VC-001 | −10%p | 0%p | −11.0초 |

- **기준 LLVM 실행.** `run_opt`를 제외하면 1순위 적중 건수가 같아도 네 문제에서 적중 여부가 바뀌었다. IC-003의 목표 순위는 3위에서 4위로 내려갔다.
- **의미 검증.** `verify_transform` 제외 조건은 전체 하네스보다 1순위 적중이 한 건 많았지만 IC-003과 VC-005에서 목표가 4위로 밀렸다. 이 실험은 제출 순위로 채점하므로 의미 검증을 생략해도 안전하다는 결론을 내릴 수 없다. 시간 차이에는 에이전트의 선택과 대기 시간도 포함된다.
- **비용 비교.** `compare_cost` 제외 조건에서 기존 1순위 적중 네 건이 2~3위로 내려갔고 두 건은 1위로 올라갔다. Top-3는 두 조건 모두 20/20이었다.

## 함수 선택 사례

**VC-001**에서는 전체 하네스가 목표 함수 `f1`을 1위에 놓았다. 도구를 하나씩 제외한 세 조건에서는 모두 2위였다. 전체 하네스는 다른 후보 `f3`의 셔플이 한 개 줄어도 예상 처리량이 같다고 기록했다. 비용 비교를 제외한 세션은 `f3`을 선택하고 `f1`의 타깃 비용을 확인하지 못했다고 기록했다. [기존 결과](../llvm-opt-mini/results.json)와 [새 결과](results.json)에서 각각 `s049`를 확인할 수 있다.

**VC-004**에서는 반대 방향의 변화가 관찰됐다. 전체 하네스는 `f0`의 벡터 비교 변환을 검증했으나 정적 비용 추정치가 양쪽 모두 4.3사이클이라고 기록하고 `f1`을 우선했다. 비용 비교를 제외한 세션은 목표였던 `f0`을 1위로 선택했다. 두 배치의 `s018`에 해당한다. 이 두 사례는 최종 제출 근거를 보여 주며 도구의 인과적 효과를 입증하지는 않는다.

## 해석 범위

- 한 문제의 차이가 5%p다. 조건별 1회이며 기존 세 조건은 12월 16일, 도구 제거 세 조건은 12월 17일에 실행했다. 모델 응답 변동과 두 실행 시점의 서비스 부하를 분리할 수 없다.
- [기존 텍스트 유사도 기준선](../llvm-opt-mini/README.md)도 Top-3에서 20/20을 기록했다. 이 데이터셋에서는 Top-3가 높다는 사실만으로 조사 능력을 구별하기 어렵다.
- 단일 함수 LPO 실험과 단일 함수 도구 제거 예비 실험에는 함수 선택 과정이 없어 이 표에 합산하지 않았다.

## 실행 기록 검증

기존 60회와 신규 60회 모두 Codex 0.177.4, `gpt-6.3-astra`, 추론 강도 `ultra`가 세션 메타데이터에 기록되었다. 신규 60회의 하네스 도구 호출은 총 486건이었다. 제외 도구를 요청한 사례는 없었다. 56회는 호출 한도 전에 제출했고 4회는 10회를 모두 쓴 뒤 제출했다. 시간 초과나 누락은 없었다. 기존 3건, 신규 11건의 JSON 입력 오류는 같은 세션에서 수정되었다. 이때 소요된 시간도 포함했다. 세션별 외부 웹 검색 호출 기록은 없었다. 명령 제한은 에이전트 지침으로 적용하였다.

원본 세션의 입력, 도구 목록, 호출·응답, 종료 시각, 제출 기록을 점검했다. 기존 60회는 보관된 채점 결과와 원본 로그가 일치했다. 여섯 조건의 Top-1과 Top-3는 데이터셋의 공개 채점기와 일치했다.

## 실험 방법

[LLVM-Opt-Mini 7b0be4e](https://github.com/hunterhhunter/LLVM-Opt-Mini/tree/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030)의 모듈 20개에 조건을 한 번씩 적용했다. 모듈마다 O3 적용 전 익명 함수 5개가 있다. 해당 PR의 변경을 LLVM 23.1.8에 이식했을 때 그 모듈에서 O3 본문이 바뀐 함수를 목표로 지정했다. 에이전트에게는 정답과 패치를 제공하지 않았다. 순위는 조사 우선순위이며 다른 함수에도 유효한 개선이 있을 수 있다.

- [기존 실험](../llvm-opt-mini/README.md)의 IR 단독, 기본 LLVM CLI, 전체 하네스 60회를 재사용했다. 새로 실행한 60회에서는 전체 도구 15개 중 하나만 제거하여 14개를 제공했다. 제외 대상은 기존 전체 하네스 20회에서 매번 호출된 세 도구다. 어느 도구를 어떤 순서로 쓸지는 에이전트가 선택했다.
- 두 배치의 입력 해시, 타깃 옵션, 과제, 공통 지침, 실행기, LLVM 및 분석기 바이너리 해시를 대조했다. 조건별 도구 설명은 해당 목록에 맞춰 제공했다. 비용 비교 도구를 제외할 때는 해당 도구의 인자 안내도 제외했다.
- Codex에서 이전 대화를 상속하지 않는 서브에이전트를 세션별로 배정하고 최대 3개씩 실행했다. 배치별 문제 배정 시드는 1216이었다. 실행 한도는 세션당 300초, 요청 20,000자, 도구 10회다. 10회 사용 후에도 최종 답안은 제출할 수 있다.
- Top-1과 Top-3는 지정한 함수가 최종 순위에 각각 1위, 3위 이내로 포함된 모듈 수를 20으로 나눈 값이다. 미제출은 두 지표 모두 실패로 집계한다. 순위 평가는 제출한 대체식의 의미 보존이나 실행 성능을 판정하지 않는다.
- 평균 실행 시간은 하네스의 첫 과제 전달 기록부터 최종 제출까지 모듈별 경과 시간을 평균한 값이다. 대체 IR 생성, 검증, 모델 응답 대기, 스케줄링, 오류 수정 시간이 포함되고 사후 채점은 제외된다.

## 토큰 사용량

[세션별 CSV](tokens-by-session.csv)는 위 120개 Codex 세션의 클라이언트 토큰 기록이고, [조건별 요약](token-summary.csv)은 이를 합산한 결과다. 하네스 개발과 논문 작성 세션은 제외했다. `case_id`, `arm`, `batch`, `session`으로 문제·조건·실행 배치·세션을 구별한다. 실행기 자체의 계측값은 아니며 원본 클라이언트 로그는 공개 자료에 포함하지 않았다.

- `input_tokens`는 누적 입력으로, `cached_input_tokens`와 `uncached_input_tokens`의 합이다.
- `output_tokens`에는 `reasoning_output_tokens`가 포함된다. `total_tokens`는 입력과 출력의 합이며 캐시·추론 토큰을 다시 더하지 않는다.
- `mean_*`는 해당 조건의 세션당 평균이다. `cached_input_pct`는 캐시된 입력 합계를 전체 입력 합계로 나눈 백분율이다.
- 도구 실행 후 이전 대화가 다음 요청에 다시 포함되면 입력에 누적된다. 총 토큰 비율을 과금액이나 연산량의 비율로 해석하지 않는다.

전체 입력 32,173,098개와 출력 287,904개를 합해 총 32,461,002개다. 입력의 95.78%가 캐시됐다. 아래 명령은 Python 표준 라이브러리만으로 세션별 CSV를 재집계해 공개 요약과 바이트 단위로 비교한다. 원본 로그에서 세션별 수치를 추출하는 과정까지 재검증하는 명령은 아니다.

```bash
python3 -B -m benchmarks.llvm_opt_mini.tokens \
  experiments/mini-rank-ablation/tokens-by-session.csv \
  --check experiments/mini-rank-ablation/token-summary.csv
```

`--check`를 생략하면 요약 CSV를 표준 출력으로 보낸다. `--out 새파일.csv`로 별도 저장할 수 있으며 기존 파일은 덮어쓰지 않는다.

## 원자료와 재집계

[조건별 결과](summary.csv) · [모듈별 순위와 시간](by-task.csv) · [Full 대비 Top-1·Top-3 적중 여부가 바뀐 문제](paired-changes.csv) · [새 실행의 제출과 호출 기록](results.json) · [기존 실행 원자료](../llvm-opt-mini/results.json) · [조건별 순위 제출](predictions/) · [실행 환경 점검표](session-audit.csv)

실험별로 동일한 세션 번호를 사용하므로 조건과 세션 번호를 함께 확인한다. `by-task.csv`의 `rank`가 0이면 해당 함수는 제출 순위에 없다. 아래 명령은 프로젝트 루트에서 실행한다. 순위 교차 검사는 공개 데이터셋과 저장된 제출 파일만 사용한다.

```bash
data=../LLVM-Opt-Mini
for file in experiments/mini-rank-ablation/predictions/*.jsonl; do
  echo "$file"
  python3 -B "$data/scripts/score_search.py" "$file"
done
```

원본 세션 로그와 로컬 실행 환경은 저장소에서 제외했다. 아래 명령은 원본 로그를 별도로 보유한 경우에만 실행한다. 두 경로를 각 배치의 `manifest.json`이 있는 디렉터리로 바꾸고 [환경 설정](../../benchmarks/llvm_opt_mini/README.md)을 적용한다. 실행기와 로그를 대조하고 나서 정답표를 열어 순위를 계산한다.

```bash
source build/mini-env.sh
baseline=/path/to/baseline-run
ablation=/path/to/ablation-run
tmp=$(mktemp -d)
python3 -B -m benchmarks.llvm_opt_mini.rank_ablation \
  "$baseline" "$ablation" ../LLVM-Opt-Mini "$tmp/report"
```

별도로 같은 실험을 준비하려면 아래 명령으로 새 배정표를 만들고 [실행 절차](../../benchmarks/llvm_opt_mini/README.md)에 따라 세션별로 독립 실행한다. 초기화 명령 자체는 에이전트를 호출하지 않는다.

```bash
source build/mini-env.sh
python3 -B -m benchmarks.llvm_opt_mini .harness/new-mini-ablation init \
  --dataset ../LLVM-Opt-Mini --seed 1216 --agent 'Codex default, fresh subagent, fork_turns=none' \
  --arms no_run_opt no_verify_transform no_compare_cost
```

기존 실행의 공통 안내에서 세션별 명령 경로와 ID만 바꾸었다. `build/mini-drop s001 start`와 `build/mini-drop s001 step`은 각각 `python3 -B -m benchmarks.llvm_opt_mini .harness/mini-ablate1/s001 start`와 해당 `step` 명령을 호출하는 래퍼다.

> Blind compiler trial. Use only exec_command `build/mini-drop sNNN start` then `build/mini-drop sNNN step` with one JSON action on stdin per call until finish per task. Use quoted heredoc, yield_time_ms 30000, collect pending stdout via write_stdin. No other commands, computations outside session, files, memory, web, previous tasks or agents. Return only finished or blocking error.
