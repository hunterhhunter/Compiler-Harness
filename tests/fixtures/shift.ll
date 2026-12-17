define i8 @src(i8 %x) {
  %a = shl i8 %x, 1
  %b = lshr i8 %a, 1
  ret i8 %b
}

define i8 @tgt(i8 %x) {
  ret i8 %x
}
