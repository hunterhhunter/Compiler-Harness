# VC-006의 보조 검증

[s037.ll](s037.ll)과 [s039.ll](s039.ll)의 원본 함수는 [기존 호환 예제](https://github.com/hunterhhunter/LLVM-Opt-Mini/blob/7b0be4edf6b60cb372cd947d1a1a13c9f2a56030/dataset/vectorcombine/VC-006/o3/proof.ll)에서 가져왔다. 대체 함수는 해당 실행이 제출한 코드이며 s039의 마지막 마스크는 기존 예제처럼 두 번째 poison 피연산자의 첫 lane을 고르도록 바꿨다.

아래 명령은 프로젝트 루트에서 실행한다. [검증 로그](logs.json)의 일반 키는 첫 번째 명령의 결과이고 `-restricted`가 붙은 키는 두 번째 명령의 결과다. 두 결과 모두 주 점수에 추가하지 않았다.

```bash
source build/mini-env.sh
for input in experiments/llvm-opt-mini/mask-review/*.ll; do
  "$ALIVE_TV" "$input"
  "$ALIVE_TV" --disable-undef-input "$input"
done
```
