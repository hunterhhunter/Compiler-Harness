# LPO 비교 실행기

이 실행기는 두 종류의 입력을 처리한다. [LLVM-Opt-Mini](https://github.com/hunterhhunter/LLVM-Opt-Mini/tree/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030)의 지정 함수 20개에는 IR 단독, LPO, 전체 하네스를 한 번씩 적용한다. [LPO 논문 표 2](https://cs.uwaterloo.ca/~cnsun/public/publication/asplos26/asplos26.pdf#page=9)의 원본 함수 25개에는 공개 런처를 별도로 실행한다. [결과 보고서](../../experiments/lpo-study/README.md)에서 대상과 지표를 확인할 수 있다.

새 실행에는 아래 환경과 외부 에이전트가 필요하다. 저장된 결과표만 확인하려면 설치 없이 [공개 결과 재집계](#공개-결과-재집계)를 실행한다.

## 준비

[Mini 환경](../llvm_opt_mini/README.md)을 먼저 준비한다. 이전 채점기에는 Mini가 고정한 LLVM 14용 Alive2가 필요하다. 실험 중 LPO와 하네스에서 사용하는 검증기는 동일하게 LLVM 23.1.8에 연결한다. 빌드 스크립트는 Ubuntu 22.04의 g++ 11.4와 libz3-dev 4.8.12를 사용해 Alive2 01a5ec45 소스에서 실행 파일 하나를 만든다. 기존 저장소가 있으면 버전을 검사한다.

```bash
git clone https://github.com/arco-compilers/lpo-artifact.git build/lpo-artifact
git -C build/lpo-artifact checkout --detach 47e637067d95f696d8736f922ef722eb9266e4c7
source build/mini-env.sh
bash benchmarks/lpo_study/build-tv.sh
python3 -B -m unittest tests.test_lpo_study
run=.harness/new-study
aligned=.harness/new-study-aligned
python3 -B -m benchmarks.lpo_study "$run" init ../LLVM-Opt-Mini
```

초기화하면 총 85개 세션을 배정하고 조건별 ID를 출력한다. s001부터 s060까지는 시드 1216으로 섞은 Mini 단일 함수다. s061부터 s085는 표 2의 이슈 순서다. 입력 함수의 이름을 @src로 통일한다. Mini에서는 선언, 데이터 레이아웃, 참조한 속성 그룹과 메타데이터만 문맥으로 유지한다. 공식 모델은 함수 정의를 읽고 런처의 patch 옵션은 컴파일 시 문맥을 붙인다. 전체 하네스와 IR 조건에는 문맥을 포함한 함수와 타깃 옵션이 제공된다. 각 입력의 해시와 조건은 manifest.json에 기록한다. 모델에는 이 파일이나 채점 자료를 제공하지 않는다.

## 실행

세션마다 부모 대화가 없는 새 모델 컨텍스트를 연다. 이번 실행에서는 Codex 기본 서브에이전트에 세션 명령만 제공했다. 모델은 결과를 해석해 직접 응답한다. 아래 명령은 실험 기록을 읽을 수 있는 사람이 수동으로 조작하는 경우에도 같은 입출력 형식을 쓴다.

```bash
# lpo 세션의 예
python3 -B -m benchmarks.lpo_study "$run/s001" lpo

# ir 또는 full 세션의 예
python3 -B -m benchmarks.lpo_study "$run/s002" start
python3 -B -m benchmarks.lpo_study "$run/s002" step
```

* LPO는 [공식 launch_lpo.py](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/scripts/launch_lpo.py)를 불러와 main을 호출한다. [bridge.py](bridge.py)가 Ollama의 chat 호출을 터미널로 연결한다. 별도 API 서버를 호출하지 않는다. WAITING이 나올 때마다 JSON 메시지 배열에 대한 모델의 답만 입력하고 마지막에 END 한 줄을 덧붙인다. 프로그램이 종료될 때까지 같은 터미널에서 반복한다. 코드 블록 제거, opt -O3, 줄 수 필터, Alive2 호출, 피드백과 저장은 공식 코드가 담당한다. 원래 도구 경로는 고정한 실행 파일로 설정하고 opt에 문제별 플래그를 추가한다. 임시 파일을 읽을 수 있을 때 표준 출력과 모델의 원문 응답을 저장한다. 모델에는 문제 번호와 정답을 전달하지 않는다.
* ir과 full은 start가 제공한 형식에 따라 매번 JSON 한 개를 step의 표준 입력으로 보내며 finished가 나올 때까지 반복한다. [기존 실행기](../llvm_opt_mini/runner.py)의 도구 디스패치, A 지침, 종료 규칙을 상속했다. 단일 함수용 지시문과 검증기 경로는 [study.py](study.py)에 있다. 두 조건의 한도는 도구 요청 10회, 요청 20,000자, 300초다.
* 두 프로토콜 모두 한 세션 안에서 이전 피드백을 볼 수 있다. 모델에 제공된 명령 제한은 지침으로 적용했다. 운영체제 수준에서 경로를 분리하지 않았다. 모델의 정확한 빌드, 온도와 토큰 소비는 측정할 수 없었다.

## 타깃 점검과 채점

최초 실행에서 opt의 -mtriple 옵션이 후보에 추가한 타깃 정보가 일부 원본에 없었다. 다섯 세션 모두에서 [align.py](align.py)로 opt가 선택하는 triple과 data layout을 컴파일 문맥에 넣어 별도로 실행한다. 최초 응답을 재사용하려면 메시지가 정확히 일치해야 한다. 새 피드백에만 모델 응답이 필요하다. 첫 실행은 보존한다.

```bash
for sid in s011 s021 s023 s037 s055; do
  python3 -B -m benchmarks.lpo_study.align "$run/$sid" "$aligned"
done
python3 -B -m benchmarks.lpo_study.checks ../LLVM-Opt-Mini
python3 -B -m benchmarks.lpo_study.report "$run" ../LLVM-Opt-Mini build/new-results "$aligned"
python3 -B -m benchmarks.lpo_study.filter_review "$run" build/new-results/results.json
```

[채점기](report.py)는 Mini 단일 함수에서 함수 이름을 원상복구한 뒤 [원래의 비교 로직](../llvm_opt_mini/judge.py)을 호출한다. 위치는 이미 주어졌으므로 내부적으로 양측에 같은 ret 위치를 부여하고 순위와 위치 점수는 보고하지 않는다. 기존 채점기의 엄격한 판정과 별도로 LLVM 23.1.8용 Alive2에서 모듈 둘을 직접 비교한다. 후자는 원본에서 후보로 가는 의미 보존을 검사하며 조건을 추가하지 않는다. 주 지표의 판정을 바꾸지 않는다.

원본 세션 로그와 타깃 조정 재실행 로그는 저장소에 포함하지 않았다. 위 채점 명령은 직접 실행한 `$run`과 `$aligned`를 사용한다. 기존 실험의 원본 로그를 별도로 보유한 경우에는 두 경로를 해당 로그 디렉터리로 바꾸고 새 출력 디렉터리를 지정한다. 솔버의 시간 제한에 가까운 판정은 재채점 시 달라질 수 있다.

## 공개 결과 재집계

저장소 루트에서 아래 명령을 실행하면 동봉한 `results.json`으로 집계표를 다시 만든다. Python 표준 라이브러리만 사용하며 모델, LLVM과 솔버를 호출하지 않는다. 기존 판정을 합산하는 작업으로, IR의 의미 보존을 새로 검증하지 않는다.

```bash
python3 -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from benchmarks.lpo_study.report import read, summarize
source = Path("experiments/lpo-study/live")
with TemporaryDirectory() as directory:
    summarize(read(source / "results.json"), Path(directory))
    for name in ("mini.csv", "issues.csv", "summary.json"):
        assert (source / name).read_bytes() == (Path(directory) / name).read_bytes(), name
print("3 files match")
PY
```
