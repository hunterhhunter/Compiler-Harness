# LPO 공개 로그와 논문 표 2 대조

저자들이 공개한 RQ1 로그를 다시 집계했다. 이 디렉터리에서는 모델을 새로 호출하거나 Alive2 검증을 다시 수행하지 않았다. [논문 §4.2, 표 2](https://cs.uwaterloo.ca/~cnsun/public/publication/asplos26/asplos26.pdf#page=9)의 LLVM 이슈 25개, 모델 6개, 모델별 5라운드가 대상이다.

## 결과

각 값의 분모는 25개 이슈다. 평균은 5라운드에서 찾은 이슈 수의 평균이고, 누적은 5라운드 중 한 번이라도 찾은 고유 이슈 수다. 아래는 공개 로그를 기준으로 계산했다.

| 모델 | LPO− 평균 | LPO 평균 | LPO− 누적 | LPO 누적 |
|---|---:|---:|---:|---:|
| Gemma3 | 0.8 | 1.2 | 2 | 3 |
| Llama3.3 | 5.2 | 7.0 | 6 | 7 |
| Gemini2.0 | 5.8 | 7.4 | 7 | 11 |
| Gemini2.0T | 10.4 | 15.6 | 14 | 21 |
| GPT-4.1 | 2.2 | 7.4 | 7 | 13 |
| o4-mini | 10.0 | 14.2 | 14 | 18 |

[저자 집계 코드](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/parse_rq1_results.py)는 각 라운드의 `found/*.orig`를 발견 건으로 센다. 이 중 같은 경로의 `*_prompt_history.txt`가 없는 건을 LPO−로 집계했다. [공개 실행 코드](https://github.com/arco-compilers/lpo-artifact/blob/47e637067d95f696d8736f922ef722eb9266e4c7/scripts/launch_lpo.py#L362-L458)는 재시도한 경우에 기록 파일을 남긴다. 이 방식에서 LPO−는 LPO와 첫 응답을 공유하는 부분집합이다. 전체 264건 중 172건에 기록이 없었고 92건에 기록이 있었다. 여기서 92건은 피드백 이후 기록된 발견 건수로, 같은 이슈가 여러 차례 포함될 수 있다.

## 논문과의 차이

- 공개 입력 26개 중 #123175는 논문 표에서 빠져 있다. 모든 모델에서 이 파일의 발견 기록이 없어 표의 분모만 25개로 맞췄다. Gemma3 1라운드에는 `found/`가 없어 발견 0건으로 계산했다.
- 논문에 인쇄된 평균은 12개 모두 일치했다. 누적은 12개 중 11개가 일치했다. GPT-4.1 LPO는 표의 Total 행에 12건으로 적혀 있지만, 같은 표의 이슈별 행과 공개 로그에서는 모두 13건이다.
- 이슈별 300칸에서 한 곳이 달랐다. Llama3.3 LPO−의 #132508은 표에 1회, 로그에 2회로 기록됐다. 로그에서 2·4라운드에 기록 파일이 없다. 논문의 이슈별 숫자를 합치면 라운드 평균 5.0건이고, 표의 Average 행과 로그에서는 5.2건이다.
- 264건 중 #135411의 Gemini2.0T와 o4-mini 1라운드 각 한 건에 `_undecide`가 붙어 있다. 두 건도 저자 집계 방식에 따라 포함했다. 따라서 이 수치를 그대로 Alive2 검증 성공 건수로 인용하면 안 된다.

## 재현

프로젝트 루트에서 [공식 저장소](https://github.com/arco-compilers/lpo-artifact/tree/47e637067d95f696d8736f922ef722eb9266e4c7)를 `build/lpo-artifact`에 지정 커밋으로 체크아웃한 뒤 다음을 실행한다. Python 표준 라이브러리와 Git만 필요하다.

```bash
output=build/lpo-published-recheck
python3 -B experiments/lpo-study/published/recount.py --out "$output"
for name in parse-rq1.txt by-issue.csv summary.csv; do
  cmp "experiments/lpo-study/published/$name" "$output/$name"
done
```

출력 디렉터리는 새 경로여야 한다. `--out`을 생략하면 `build/lpo-published-results`를 사용하며 공개 결과를 덮어쓰지 않는다. 세 `cmp`가 출력 없이 끝나면 저장된 결과와 일치한다.

스크립트는 수정하지 않은 저자 집계기를 실행해 `parse-rq1.txt`를 저장한다. 첫 줄의 실행 경로는 저장소 기준 상대 경로로 표기한다. 이어서 [논문 이슈별 원자료를 옮긴 표](table2.txt)와 로그를 대조해 `summary.csv`와 `by-issue.csv`를 만든다. 공개본은 [표준 출력](parse-rq1.txt), [모델별 요약](summary.csv), [이슈별 비교 및 라운드 번호](by-issue.csv)다. `paper_*`는 논문 요약 행, `paper_rows_*`는 논문 이슈별 행으로 재계산한 값, `archive_*`는 공개 로그 집계값이다. Gemini2.0T의 공개 폴더명은 `gemini-2.0-flash-low`다.
