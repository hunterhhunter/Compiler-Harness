define i32 @branch_example(i32 %x) {
entry:
  %q = and i32 %x, 255
  %small = icmp ult i32 %q, 16
  br i1 %small, label %left, label %right
left:
  %d = add i32 %q, %q
  br label %join
right:
  br label %join
join:
  %v = phi i32 [ %d, %left ], [ %q, %right ]
  ret i32 %v
}
