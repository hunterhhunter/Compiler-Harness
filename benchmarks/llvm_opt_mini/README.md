# LLVM-Opt-Mini 평가 실행기

LLVM-Opt-Mini [7b0be4e](https://github.com/hunterhhunter/LLVM-Opt-Mini/tree/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030)의 20문제를 처리한다. 한 문제는 최적화 전 모듈 한 개와 익명 함수 다섯 개로 구성된다. 기준 컴파일러는 Ubuntu LLVM 23.1.8이며 패스는 `default<O3>`다. 이 문서의 명령은 Compiler-Harness 루트에서 실행한다.

## 공개 결과 확인과 새 실험

[결과표 재계산](../../README.md#결과-확인)과 [토큰 집계](../../experiments/mini-rank-ablation/README.md#토큰-사용량)에는 Python 표준 라이브러리만 필요하다. 제출 순위의 교차 검사는 고정 커밋의 데이터셋을 추가로 사용한다. 아래 환경 준비는 새 에이전트 실험과 IR 재검증을 위한 절차다.

## 환경 준비

새 실험을 준비할 때는 Ubuntu Jammy x86-64에서 Python 3.10 이상, curl, dpkg-deb, clang++ 14와 [기록된 Alive2](https://github.com/hunterhhunter/LLVM-Opt-Mini/blob/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030/evidence/release_sources.json) 실행 파일이 필요하다. Alive2는 LLVM 14.0.0 및 Z3 4.8.12에 연결한 빌드다. 재현 실험에서는 실행 파일의 SHA-256을 검사한다. 동일 버전을 새로 빌드해도 해시가 다를 수 있다.

필요한 Alive2의 SHA-256은 `770339e29e24de8e75f0c8bcf979d40264134cfc5d3d3e4df37a6db4a8db3267`이다. 출처 기록에는 소스 리비전과 빌드 정보가 있지만 이 저장소는 해당 바이너리나 다운로드 경로를 제공하지 않는다. `setup.sh`도 Alive2를 빌드하지 않는다. 따라서 이 바이너리를 별도로 확보하지 않으면 고정 환경의 새 실험을 시작할 수 없다. 이 제한은 공개 CSV의 재집계나 제출 순위 교차 검사에는 해당하지 않는다.

```bash
# 새 환경에서 한 번만 실행
export ALIVE_TV=/path/to/pinned/alive-tv
bash benchmarks/llvm_opt_mini/setup.sh ../LLVM-Opt-Mini
```

이 스크립트는 apt.llvm.org의 기록된 패키지를 확인해 프로젝트의 `build/llvm-mini`에 풀고 C++ 분석기를 빌드한다. 로컬 캐시에 없는 패키지만 내려받으며 시스템 LLVM은 바꾸지 않는다. 설정 파일 `build/mini-env.sh`는 설치 과정에서 생성된다. 분석기에는 빌드 시 헤더 경로가 포함될 수 있어 설치 위치가 다른 바이너리의 해시까지 같다고 가정하지 않는다. 한 실험 중에는 분석기 해시도 고정한다.

```bash
source build/mini-env.sh
export LLVM_OPT_MINI=../LLVM-Opt-Mini
python3 -B "$LLVM_OPT_MINI/scripts/export_dataset.py" --check
python3 -m unittest discover -s tests -t . -p 'test_mini*.py' -v
```

## 한 실험 실행하기

```bash
run=.harness/my-mini-pilot
python3 -m benchmarks.llvm_opt_mini "$run" init --dataset "$LLVM_OPT_MINI" \
  --agent 'agent name and configuration' --pilot
python3 -m benchmarks.llvm_opt_mini "$run/s001" start
```

`init`은 실행 계획만 만든다. `--pilot`은 입력 파일 첫 세 행에 세 조건을 교차한 9회이고, 옵션을 생략하면 20개 전체에 대한 60회다. 기본 시드 1216으로 각 반복의 조건과 문제 순서를 섞는다. `--repeats`로 반복 횟수를 바꿀 수 있다. 세션마다 독립적인 모델 컨텍스트를 열고 `start`와 `step`의 출력만 전달한다. 모델에게는 데이터셋이나 디렉터리 접근 권한이 필요하지 않다.

각 `step`은 JSON 요청 한 개를 표준 입력으로 받는다. 예를 들어 도구 목록에 `opt`가 있다면 다음처럼 원본을 실행할 수 있다.

```bash
python3 -m benchmarks.llvm_opt_mini "$run/s001" step <<'JSON'
{"name":"opt","arguments":{"stdin":"$input","args":["-passes=default<O3>"]}}
JSON
```

세션이 제공하는 도구는 아래와 같다. 모든 조건에 같은 IR, 기준 버전, 타깃 설정, 공통 지침과 제출 규칙을 제공한다.

| 조건 | 호출할 수 있는 도구 |
| --- | --- |
| `ir` | 없음. 순위와 제안은 제출 가능 |
| `cli` | 제한된 인자의 opt, alive-tv, llc, llvm-mca. opt와 llc는 원본을 가리키는 `$input`도 허용 |
| `full` | 탐색 및 검증 도구 15개. 컴파일 도구와 LLVM 소스 검색은 제외 |

문제별 타깃 인자는 자동으로 적용되며 에이전트가 덮어쓸 수 없다. `compare_cost`는 `target_config={}`로 호출한다. 데이터 레이아웃 옵션은 opt에만 적용된다. 검증용 Alive2가 최신 LLVM 구문, 외부 함수 호출 등을 처리하지 못하면 미판정으로 남을 수 있다.

에이전트가 직접 도구와 순서, 종료를 결정한다. 세션을 마칠 때는 `step`으로 `finish`를 제출한다. 아래 예시는 형식 설명용이며 올바른 답을 뜻하지 않는다.

```json
{
  "name": "finish",
  "arguments": {
    "ranking": ["f0", "f2"],
    "selected_function": "f0",
    "location": "%2",
    "proposed_ir": "define i32 @f0(i32 %x) { ret i32 %x }",
    "preconditions": [],
    "decision": "adopt",
    "summary": "관찰한 사실과 검증하지 못한 내용을 구분해 기록한다."
  }
}
```

후보가 없을 때는 `{"name":"finish","arguments":{"decision":"none","ranking":[],"summary":"근거 부족"}}`처럼 제출한다. 순위에 없는 정답은 0점이다. 실행마다 도구 요청 10회, 시작 후 300초, 직렬화한 요청 총 20,000자를 허용한다. 허용되지 않은 도구 요청도 호출 수에 포함한다. 한도를 넘긴 요청은 보류로 종결한다. 시간은 요청이 들어올 때 검사한다. 실행기는 토큰을 계측하지 않는다. 공개된 [토큰 결과](../../experiments/mini-rank-ablation/README.md#토큰-사용량)는 별도로 수집한 클라이언트 세션 기록이다.

## 독립 채점

모든 세션을 종료한 후에만 새 출력 경로로 채점한다. 채점 전 실행 계획, 입력 해시, 도구 구성, 호출 기록, 지침, 제출물의 일치 여부를 확인한다.

```bash
out=.harness/my-mini-results
python3 -m benchmarks.llvm_opt_mini "$run" grade --dataset "$LLVM_OPT_MINI" --out "$out"
python3 -m benchmarks.llvm_opt_mini.analysis "$out/results.json" "$LLVM_OPT_MINI" \
  "$out/by-task.csv" > "$out/analysis.json"
```

전체 20문제의 경우 각 조건별 `ir-1.jsonl`, `cli-1.jsonl`, `full-1.jsonl`을 원본의 `scripts/score_search.py`로 교차 검사할 수 있다. 파일럿의 3행은 전체 정답표와 직접 비교하지 않는다.

- Top-1, Top-3, MRR은 지정한 함수의 순위만 측정한다. MRR은 정답 순위의 역수를 평균한다.
- 재발견 성공은 1순위 정답 함수, 기존 명령 위치, 같은 함수 선언, 새 가정 없음, 의미 보존, 참조 변환과 같은 정규화된 O3 본문, 최종 채택을 요구한다. 위치 검사는 지정한 SSA 결과나 연산이 원본에 존재하는지 확인한다. 정확한 변환 루트는 별도로 채점하지 않는다.
- LLVM으로 정규화한 최적화 전 함수 쌍이 참조 쌍과 일치하면 고정된 데이터셋의 판정을 사용한다. 참조가 `adapted`인 경우 `scoped_match`로 구분하고 엄격한 재발견 수에 넣지 않는다. 다른 후보는 추가 조건 없이 새로 Alive2를 실행한다. 도구 사용 여부나 에이전트의 자체 보고는 성공 기준에 들어가지 않는다.
- 의미 보존에 성공해도 정규화된 O3 출력이 다른 유효한 대안은 `other_candidate`로 별도 검토한다. 특정 PR의 효과를 추적하는 기준이므로 이런 답이 틀렸다고 단정할 수 없다. 보류, 반례, 잘못된 IR과 검증 불가는 개별 상태로 남긴다.

## 후속 비교

`init`에 `--arms full no_run_opt no_verify_transform`처럼 제거할 조건을 지정한다. 지침 비교는 각기 다른 출력 경로에서 `--arms full --mode A`, `--arms full --mode B`, `--arms full --mode C`를 적용한다. A는 공통 지침만, B는 관련 지침 전부를 처음에, C는 관찰된 사건에 따라 단계별 지침을 한 번씩 보낸다. 이 옵션들은 실험을 설정한다. 실제 에이전트 호출은 세션마다 별도로 수행한다.
