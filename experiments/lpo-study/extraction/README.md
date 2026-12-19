# LPO 추출기가 LLVM-Opt-Mini에서 남긴 명령열

[공식 LPO 추출기](https://github.com/arco-compilers/lpo-artifact/tree/47e637067d95f696d8736f922ef722eb9266e4c7)를 수정 없이 빌드해 [LLVM-Opt-Mini](https://github.com/hunterhhunter/LLVM-Opt-Mini/tree/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030)의 익명 모듈 20개에 적용했다. **O3를 거친 모듈에서 지정 함수 20개 중 16개가 추출 결과의 출처로 남았다.** 이 실험은 모델 호출 전에 조사할 수 있는 코드의 범위를 측정한다. 순위, 변환 성공률, 실행 속도는 측정하지 않았다.

| 입력 | 추출된 명령열 | 제거된 중복 | 출처 함수 | 지정 함수 중 출처로 남은 수 | 지정 함수에서 나온 명령열 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 배포된 원본 모듈 | 110 | 7 | 91/100 | 17/20 | 19 |
| LLVM 23.1.8 `default<O3>` 적용 후 | 110 | 8 | 87/100 | 16/20 | 18 |

모듈 하나에는 함수가 5개 있다. 출력 파일 첫 줄의 출처 함수명을 세고 두 조건의 추출을 모두 마친 뒤 정답과 연결했다. 출처가 같은 명령열이 여러 개여도 함수는 한 번만 센다. 각 문제를 독립 프로세스로 실행해 [중복 제거](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/lib/Deduplicator.cpp#L393-L408)가 다른 문제에 영향을 주지 않게 했다. 두 조건 모두 추출기 파싱 오류가 없었다. [LPO 기본 전처리](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/scripts/launch_lpo.py#L239-L267)대로 원래 모듈에 각 명령열을 덧붙여 `opt -passes=verify`를 실행한 결과, 220개 모두 문법과 LLVM IR 구조 검사를 통과했다.

## O3에서 빠진 지정 함수 4개

- IC-002에서 `llvm.usub.sat`의 결과는 `switch`가 사용한다. 추출기는 [기본 블록의 종결 명령과 PHI를 건너뛰고](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/lib/Extractor.cpp#L360-L390) 블록 안에서 명령열을 만든다.
- VC-003에서 셔플 결과는 `store`에 쓰인다. [void 명령으로 새 명령열을 시작하지 않고 명령이 2개 이상일 때만 추출](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/lib/Extractor.cpp#L442-L470)해 이 함수에서 남은 명령열이 없다.
- VC-001에서 앞선 대조 함수의 명령열과 중복이 발생했다. 해당 모듈에서는 중복 5개가 제거됐고 지정 함수 `f1`만 분리해 재실행하면 4개가 나온다. 중복 제거 후 출처가 사라져도 다른 함수에 같은 패턴이 남을 수 있다.
- IC-005에서 O3 후에는 `sdiv`와 반환만 남는다. 원본에서도 지정 함수에서 추출된 명령열은 `srem`과 `icmp`뿐이라, 목표인 `sdiv exact`에 필요한 `llvm.assume`과 나눗셈이 함께 들어 있지 않았다. 이 사례는 함수 출처가 남아도 최적화에 필요한 연산들이 함께 보존되지는 않을 수 있음을 보여준다.

## 재실행

저장소 루트에서 [LLVM-Opt-Mini 실행 환경](../../../benchmarks/llvm_opt_mini/README.md)을 준비한다. LPO 체크아웃은 `build/lpo-artifact`에 위 커밋으로 고정한다. 이 실험에서는 Clang 14.0.0과 LLVM 23.1.8의 헤더 및 공유 라이브러리를 사용했다. 공식 C++ 파일을 직접 컴파일하며 예외를 사용하는 추출기를 위해 `-fexceptions`를 지정한다.

```bash
source build/mini-env.sh
output=build/lpo-extractor-recheck
python3 experiments/lpo-study/extraction/run.py --out "$output"
cmp experiments/lpo-study/extraction/coverage.csv "$output/coverage.csv"
```

출력 디렉터리는 새 경로여야 한다. `--out`을 생략하면 `build/lpo-extractor-study/run-*`를 새로 만든다. 선택한 경로는 표준 출력과 `build/lpo-extractor-study/last-run.txt`에 남고, 재계산한 `coverage.csv`도 그 경로에 저장된다. 공개 CSV는 덮어쓰지 않는다.

[실행 스크립트](run.py)는 `opt`, `tasks.jsonl`, `labels.jsonl`의 SHA-256을 검사한다. O3 실행에는 과제별 타깃 플래그를 적용한다. 각 실행의 모듈, 로그와 명령열은 출력 폴더의 `{original,o3}/<task_id>/`에 있다. `extracted/`에는 LPO가 읽는 명령열과 원본 모듈이, `diagnose/`에는 출처로 남지 않은 함수를 `llvm-extract`로 분리한 보조 실험이 있다. [문제별 CSV](coverage.csv)의 `only_in_isolation`은 분리하면 명령열이 나오는 경우이고 `no_sequence`는 분리해도 나오지 않는 경우다. 기존 실험에서는 새 디렉터리에서 두 번 실행해 CSV가 바이트 단위로 같은 것을 확인했다.
