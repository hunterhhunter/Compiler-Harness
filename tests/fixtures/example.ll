define i32 @example(i32 %x, i32 %y) {
entry:
  %q = udiv i32 %x, %y
  %p = mul i32 %q, %y
  %r = add i32 %p, %q
  ret i32 %r
}
