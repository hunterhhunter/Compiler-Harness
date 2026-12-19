# A·B·C 실행 방법

[결과와 한계](../../experiments/abc-pilot/README.md) · [지침 원문](01-system-prompt.md) · [전달 정책](../../harness/guidance.py) · [실행 루프](../../harness/agent.py)

| 조건 | 시작 | 도구를 호출한 뒤 |
| --- | --- | --- |
| A | 공통 지침 | 새 지침 없음 |
| B | 공통 지침과 입력에 해당하는 지침 전부 | 새 지침 없음 |
| C | 공통 지침과 첫 안내. IR이면 탐색 범위, 모델이면 진입점 | 관찰한 사건에 해당하는 B의 문구를 한 번씩 추가 |

C는 응답의 구조화된 필드를 사용한다. 예를 들어 `read_ir`에서 명령이 보이면 사용처와 가설 기록에 대한 안내를, `verify_transform`에서 반례가 나오면 해당 판정에 대한 안내를 보낸다. 같은 실행에서 이미 전달한 문구는 생략한다. 어느 조건이든 호출 순서와 종료는 에이전트가 고른다. 모든 문구는 지침 원문의 네 개 `text` 블록에서 읽는다.

## 한 세션 실행

[환경 설정](../harness-usage.md)을 마친 뒤 저장소 루트에서 실행한다. 아래 예제의 마지막 줄은 실제 에이전트가 응답을 고르는 자리에 도구 요청 하나를 직접 넣은 것이다.

```bash
python3 -m harness.agent --root .harness/sample init --mode C --ir tests/fixtures/example.ll --stage unknown --budget 10
python3 -m harness.agent --root .harness/sample start
python3 -m harness.agent --root .harness/sample step <<'JSON'
{"name":"verify_ir","arguments":{"ir":"define i8 @f(i8 %x) { ret i8 %x }"}}
JSON
```

- 준비된 IR은 `--ir`로 지정한다. `before_o3`와 `after_o3`는 준비자가 확인해 기록하는 시점이다. 기본값은 `unknown`이다. 모델부터 시작하려면 새 폴더에서 `--ir … --stage …`를 `--model examples/dense.mlir`로 바꾼다.
- IR 과제에는 15개, 모델 과제에는 컴파일 도구를 포함한 17개를 공개한다. 두 경우 모두 `search_llvm_source`를 숨기고 실행도 제한한다. `Runtime`을 직접 사용할 때는 18개 도구가 제공된다.
- 실행마다 새 폴더를 쓴다. `start`를 다시 실행하면 마지막으로 전달한 관찰 하나가 돌아오며 예산이 복원되지 않는다. `step`은 표준 입력에서 한 요청을 읽는다. 알려지지 않은 도구나 잘못된 도구 인자도 호출 수에 포함된다. JSON 형식 오류는 호출 전에 보고한다.
- `finish`는 예산에 포함되지 않는다. `decision`은 `adopt`, `reject`, `defer`, `none` 중 하나다. `candidate_version`이 있으면 그 ID가 반환된 호출을 `evidence`에 인용한다. 하네스가 참조의 존재를 확인하고 평가자가 증거의 적합성을 판정한다.
- 세션은 한 입력의 가장 중요한 결론 하나를 받는다. 조사한 다른 후보와 반례도 호출 기록에 남는다. `budget_exhausted`는 마지막 도구 호출까지 쓴 뒤 제출한 결론을 뜻한다. `decision.json`이 없는 중단 실행은 미완료다.

## 같은 조건으로 다시 실험하기

[고정 리비전](https://github.com/arco-compilers/lpo-artifact/tree/47e637067d95f696d8736f922ef722eb9266e4c7/previously_reported)의 `issue_141479_src.ll`과 `issue_132508_src.ll`을 준비하고 `--lpo-dir`에 해당 폴더를 지정한다.

```bash
python3 -m benchmarks.abc --root .harness/repeat --lpo-dir .harness/lpo-prep/previously_reported --agent 'Codex default, fresh subagent, fork_turns=none'
```

[준비 코드](../../benchmarks/abc.py)가 원본 해시, 최초 O3와 익명화 결과를 확인한 뒤 `r01`부터 `r18`까지 준비한다. `--agent`는 실험 기록용 이름이다. 모델 호출은 외부 에이전트가 담당한다.

각 폴더를 이력이 없는 별도 에이전트 하나에 배정한다. 이 파일럿에서는 각각 `fork_turns=none`으로 생성했다. 공통 과제 설명으로 해당 폴더의 `start` 출력과 이어지는 지침을 따르고, `step`을 통해 한 번에 한 행동을 제출하도록 했다. 명령 출력 한도는 6,000토큰이었다. 다른 파일·세션·검색·위임을 사용하지 않고 종료 시 근거와 결론을 남기도록 했다. 이 부분은 실험 지시이며 운영체제 수준의 격리는 제공하지 않는다.

```bash
python3 -m harness.agent --root .harness/repeat/r01 start
python3 -m harness.agent --root .harness/repeat/r01 step
```

실행이 끝나면 아래처럼 집계한다. 원본과의 추가 검증에는 새 검증 폴더를 지정한다. 원본 세션 로그는 저장소에 포함하지 않으며, 공개한 집계 결과는 [experiments/abc-pilot](../../experiments/abc-pilot/README.md)에 있다.

```bash
python3 -m benchmarks.report .harness/repeat --lpo-dir .harness/lpo-prep/previously_reported --recheck-dir .harness/recheck-repeat
```

[집계 코드](../../benchmarks/report.py)는 전체 18건이 있어야 동작한다. 입력 해시, 실행 조건, 지침 시점, 후보별 상태, 호출 기록과 인용을 확인한다. 추가 검증은 별도 실행이므로 매번 새 호출 ID가 생긴다.

## 실행 기록

| 파일 | 확인할 내용 |
| --- | --- |
| `run.json` | 실행 조건과 입력·지침·코드·바이너리 해시 |
| `events.jsonl` | 최초 메시지, 요청별 관찰, 실제 전달한 지침과 잔여 예산 |
| `calls.jsonl`, `logs/` | 도구 입출력과 실제 실행 명령 |
| `artifacts/`, `candidates/`, `attempts.jsonl` | IR, 후보 버전과 검증 결과 |
| `decision.json` | 종료 사유, 대표 결론과 근거 호출 |
| [results.json](../../experiments/abc-pilot/results.json) | 사후 채점, 원본 재검증 ID, 조건별 합계 |

실행 중에는 관찰 가능한 증거와 간단한 결론만 저장한다. 현재 세션 안에서 앞선 메시지를 유지하는 일은 에이전트 클라이언트가 맡는다.
