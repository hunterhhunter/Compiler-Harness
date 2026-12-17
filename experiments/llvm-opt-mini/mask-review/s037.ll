; Adapted from the LLVM regression test identified in metadata.json.
; SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception

define <8 x float> @src(<4 x float> %v0, <4 x float> %v1, <8 x float> %v2) {
  %v3 = shufflevector <8 x float> %v2, <8 x float> poison, <4 x i32> <i32 0, i32 1, i32 2, i32 3>
  %v4 = shufflevector <8 x float> %v2, <8 x float> poison, <4 x i32> <i32 4, i32 5, i32 6, i32 7>
  %v5 = fdiv <4 x float> %v0, %v3
  %v6 = fdiv <4 x float> %v1, %v4
  %full = shufflevector <4 x float> %v5, <4 x float> %v6, <8 x i32> <i32 0, i32 1, i32 2, i32 3, i32 4, i32 5, i32 6, i32 7>
  %v7 = shufflevector <8 x float> %full, <8 x float> poison, <8 x i32> <i32 0, i32 1, i32 2, i32 3, i32 4, i32 5, i32 6, i32 8>
  ret <8 x float> %v7
}

define <8 x float> @tgt(<4 x float> %0, <4 x float> %1, <8 x float> %2) {
  %num = shufflevector <4 x float> %0, <4 x float> %1, <8 x i32> <i32 0, i32 1, i32 2, i32 3, i32 4, i32 5, i32 6, i32 7>
  %quot = fdiv <8 x float> %num, %2
  ret <8 x float> %quot
}
