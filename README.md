# FoldScout

**LLVM IR에서 누락된 피프홀 최적화 기회를 탐색하는 LLM 에이전트 하네스**

FoldScout는 LLVM 분석·검증 도구와 호출 기록을 제공한다. 에이전트는 도구를 직접 선택해 실행하고, 반환된 결과를 근거로 조사할 함수의 순위를 정한다. 이 저장소에는 머신러닝 수업 소논문에 사용한 하네스, 평가 실행기, 실험 결과 및 최종 그림을 담았다.

[실험 결과와 분석](experiments/mini-rank-ablation/README.md) · [문제별 순위와 시간](experiments/mini-rank-ablation/by-task.csv) · [하네스 사용법](docs/harness-usage.md) · [벤치마크 실행](benchmarks/llvm_opt_mini/README.md)

## 연구 질문과 평가 방법

- **RQ1.** IR만 읽을 때, LLVM 명령행 도구를 사용할 때, 전체 하네스를 사용할 때 목표 함수의 순위는 어떻게 달라지는가?
- **RQ2.** 최적화 패스 실행, 의미 검증, 비용 비교 도구를 하나씩 제외하면 탐색 정확도와 실행 시간은 어떻게 달라지는가?

![그림 1. LLVM IR 입력부터 도구 선택, 순위 제출 및 정답 대조까지의 흐름](docs/figures/figure-1-harness-scoring.png)

**그림 1. FoldScout의 탐색 및 평가 절차** · [편집용 PowerPoint](docs/figures/LLVM-Compiler-Harness-Scoring.pptx)

1. **입력** — [LLVM-Opt-Mini](https://github.com/hunterhhunter/LLVM-Opt-Mini/tree/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030)의 InstCombine 12문제와 VectorCombine 8문제를 사용했다. 각 입력은 익명 함수 5개를 담은 O3 적용 전 LLVM IR 모듈과 타깃 설정으로 구성된다.
2. **탐색** — 에이전트가 조사할 함수와 도구를 선택한다. 하네스는 분석 결과, 변환 전후의 IR, 의미 검증 결과나 반례, 정적 비용을 반환한다. 에이전트는 결과를 보고 다음 행동을 결정한다.
3. **제출과 채점** — 에이전트가 함수 5개의 조사 순위와 최우선 함수의 대체 IR 및 판단 근거를 제출한다. 평가기는 제출된 순위를 정답표와 대조한다. 목표 함수는 해당 PR의 변경을 LLVM 23.1.8에 이식했을 때 `default<O3>` 적용 결과의 본문이 바뀐 함수다.

## 실험 결과

20개 모듈에 여섯 조건을 각각 한 번씩 적용해 총 120개 세션을 실행했다. Codex 0.177.4에서 `gpt-6.3-astra` 모델과 추론 강도 `ultra`를 사용했다. 세션마다 이전 대화를 공유하지 않았으며, 도구 호출은 최대 10회, 실행 시간은 최대 300초로 제한했다.

| 실험 조건 | Top-1 | Top-3 | 평균 실행 시간 |
| --- | ---: | ---: | ---: |
| IR-only (기준선) | **80%** (16/20) | 95% (19/20) | **27.4초** |
| Basic CLI | 70% (14/20) | **100%** (20/20) | 99.5초 |
| Full Harness | 65% (13/20) | **100%** (20/20) | 94.7초 |
| Full Harness에서 `run_opt` 제외 | 65% (13/20) | 95% (19/20) | 87.2초 |
| Full Harness에서 `verify_transform` 제외 | 70% (14/20) | 90% (18/20) | 63.4초 |
| Full Harness에서 `compare_cost` 제외 | 55% (11/20) | **100%** (20/20) | 83.7초 |

**Top-1과 Top-3**는 목표 함수가 제출 순위에서 각각 1위, 3위 이내에 든 문제의 비율이다. **평균 실행 시간**은 과제를 전달한 시점부터 최종 제출까지의 경과 시간으로, 모델 응답 대기와 도구 실행, 오류 수정 시간을 포함한다. 사후 채점 시간은 제외했다.

**RQ1.** IR-only가 목표 함수를 1순위로 가장 자주 선택했다. Full Harness는 IR-only에 비해 상위 3위 안에 목표 함수를 포함한 문제가 한 건 늘었고, 1순위로 선택한 문제는 세 건 줄었다. 평균 실행 시간은 67.3초 늘었다.

**RQ2.** Full Harness 대비 비용 비교 도구를 제외했을 때 Top-1이 10%p, 의미 검증 도구를 제외했을 때 Top-3가 10%p 하락했다. 패스 실행 도구를 제외하면 네 문제에서 1순위 적중 여부가 바뀌었지만 적중 건수는 같았다. [문제별 변화](experiments/mini-rank-ablation/paired-changes.csv)에서 각 조건의 차이를 확인할 수 있다.

한 문제가 5%p에 해당하고 조건별 반복은 1회이므로 도구별 효과를 일반화하기 어렵다. 이 평가는 지정된 PR의 **목표 함수를 얼마나 높은 순위에 놓았는지** 측정한다. 다른 함수에도 유효한 최적화가 있을 수 있으며, 순위만으로 대체 IR의 정확성이나 실행 속도 향상을 판단할 수 없다.

## 사례 분석

![그림 2. InstCombine 7번 문제와 VectorCombine 4번 문제의 원본 IR, 대체 IR, 정적 비용과 목표 순위 비교](docs/figures/figure-2-instcombine-vectorcombine.png)

**그림 2. Full Harness의 최적화 후보와 함수 선택 결과** · [편집용 PowerPoint](docs/figures/Figure-2-InstCombine-VectorCombine.pptx)

- **InstCombine 7번 문제**에서 에이전트는 `@f3`의 시프트 두 개를 제거해 연산을 3개에서 1개로 줄이는 후보를 만들고 목표 함수 `@f3`을 1위로 선정했다.
- **VectorCombine 4번 문제**에서 목표 함수 `@f0`의 대체 IR은 Alive2 검증을 통과했다. 연산 수는 4개, 정적 비용은 블록당 4.3사이클로 그대로였다. 에이전트는 루프 내 연산을 12개에서 4개로 줄일 수 있다고 판단한 `@f1`을 우선했고, 목표 함수는 2위에 놓였다.

그림의 연산 수는 `ret`을 제외한 값이며, 정적 비용은 `llvm-mca`의 추정치다.

## 결과 확인

저장소 루트에서 아래 명령을 실행하면 Python 표준 라이브러리만으로 위 표를 다시 계산할 수 있다. 모델 호출이나 LLVM 설치는 필요하지 않다.

```bash
python3 - <<'PY'
import csv
from statistics import mean

with open("experiments/mini-rank-ablation/by-task.csv", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))
print(f"{'Condition':20}  Top-1  Top-3  Avg. Time")
for arm in dict.fromkeys(row["arm"] for row in rows):
    group = [row for row in rows if row["arm"] == arm]
    ranks = [int(row["rank"]) for row in group]
    top1 = ranks.count(1) / len(group)
    top3 = sum(1 <= rank <= 3 for rank in ranks) / len(group)
    seconds = mean(float(row["seconds"]) for row in group)
    print(f"{arm:20}  {top1:5.0%}  {top3:5.0%}  {seconds:8.1f}s")
PY
```

[토큰 집계](experiments/mini-rank-ablation/README.md#토큰-사용량)도 공개된 세션별 CSV에서 다시 계산할 수 있다. 입력 캐시와 추론 토큰은 각각 입력과 출력에 포함되며, 총량에 중복해서 더하지 않는다.

[조건별 제출 순위](experiments/mini-rank-ablation/predictions/)를 공개 정답표와 직접 대조하려면 다음 명령을 실행한다. 데이터셋을 이미 받은 경우에는 기존 경로와 커밋을 확인한 후 채점 루프만 실행하면 된다.

```bash
git clone https://github.com/hunterhhunter/LLVM-Opt-Mini.git ../LLVM-Opt-Mini
git -C ../LLVM-Opt-Mini checkout --detach 7b0be4edf6b60cb372cd947d1a1a13c9f2a56030
for file in experiments/mini-rank-ablation/predictions/*.jsonl; do
  echo "$file"
  python3 -B ../LLVM-Opt-Mini/scripts/score_search.py "$file"
done
```

## 하네스와 실험 자료

하네스에는 [모델 컴파일 도구 2개](docs/1.%20compile%20tools.md), [IR 탐색 도구 10개](docs/2.%20ir%20search%20tools.md), [후보 검증 도구 6개](docs/3.%20validation%20tools.md)가 구현되어 있다. 본 실험에서는 입력 IR이 주어지므로 Full Harness에 컴파일 도구 2개와 LLVM 소스 검색을 제외한 15개를 제공했다. Basic CLI에서는 `opt`, `llc`, `alive-tv`, `llvm-mca`를 제공했다.

| 경로 | 내용 |
| --- | --- |
| [harness/](harness/) · [native/ir-query/](native/ir-query/) | Python 도구 실행 환경과 LLVM 기반 C++ 분석기 |
| [docs/harness-usage.md](docs/harness-usage.md) | 의존성, 첫 호출, 에이전트 연동 및 지원 범위 |
| [benchmarks/llvm_opt_mini/](benchmarks/llvm_opt_mini/README.md) | 새 실험의 환경 설정, 세션 배정, 제출 및 채점 방법 |
| [experiments/mini-rank-ablation/](experiments/mini-rank-ablation/README.md) | 본 실험 120회의 순위, 시간, 제출 파일 및 도구별 비교 |
| [tests/](tests/README.md) | 테스트 실행 방법과 도구별 검증 범위 |

[단일 함수 LPO 비교](experiments/lpo-study/README.md)와 [단일 함수 도구 제거 실험](experiments/tool-ablation/README.md)은 별도 실험으로 진행했다. 위 순위 평가에는 포함하지 않았다. 공개 자료에는 분석용 결과와 제출 순위를 담았으며 원본 대화 로그, 로컬 환경 및 빌드 산출물은 제외했다.

## 라이선스 및 출처

프로젝트 코드는 [MIT 라이선스](LICENSE)를 따른다. LLVM에서 유래한 IR과 실험 자료의 출처 및 이용 조건은 [LLVM-Opt-Mini 출처 안내](third_party/llvm/NOTICE.md)와 [Apache License 2.0 with LLVM Exceptions](third_party/llvm/LICENSE)에서 확인할 수 있다.
