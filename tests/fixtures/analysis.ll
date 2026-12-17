define i32 @countdown(i32 %n) {
entry:
  %step = or i32 %n, 1
  %seed = add i32 %n, 1
  br label %loop
loop:
  %i = phi i32 [ %seed, %entry ], [ %dec, %body ]
  %again = icmp ne i32 %i, 0
  br i1 %again, label %body, label %exit
body:
  %dec = sub i32 %i, %step
  br label %loop
exit:
  ret i32 %i
}

define i8 @signed_branch(i8 %x, i8 %y) {
entry:
  %v = xor i8 %x, %y
  %neg = icmp slt i8 %v, 0
  br i1 %neg, label %negative, label %positive
negative:
  ret i8 %v
positive:
  ret i8 %v
}

define float @float_value(float %x) {
entry:
  %v = fneg float %x
  ret float %v
}

define i32 @flags(i32 %x, i32 %y) {
entry:
  %sum = add nuw nsw i32 %x, %y
  %half = lshr exact i32 %sum, 1
  %r = xor i32 %sum, %half
  ret i32 %r
}

declare i32 @effect(i32)

define i32 @with_call(i32 %x) {
entry:
  %v = call i32 @effect(i32 %x)
  %r = add i32 %v, 1
  ret i32 %r
}
