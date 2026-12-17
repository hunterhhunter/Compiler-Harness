; In the first two mul instructions, only one multiplier equals the divisor.
define i32 @first(i32 %x, i32 %y, i32 %z) {
entry:
  %q = udiv i32 %x, %y
  %p = mul i32 %q, %y
  %other = mul i32 %z, %q
  %sum = add i32 %p, %other
  %indirect = mul i32 %sum, %y
  ret i32 %indirect
}

define i64 @repeated(i64 %x, i64 %y) {
entry:
  %q = udiv i64 %x, %y
  %p = mul i64 %q, %q
  ret i64 %p
}

define i32 @twins(i32 %x, i32 %y) {
entry:
  %q = udiv i32 %x, %y
  %other = udiv i32 %y, %x
  %p = mul i32 %q, %other
  ret i32 %p
}

; A name that looks like an opcode is still a function argument.
define i32 @decoy(i32 %udiv, i32 %y) {
entry:
  %p = mul i32 %udiv, %y
  ret i32 %p
}

define i32 @unnamed(i32 %0) {
  %2 = xor i32 %0, 1
  ret i32 %2
}

define i32 @also_unnamed(i32 %0) {
  %2 = sub i32 %0, 1
  ret i32 %2
}
