// A small integer dense layer with runtime-supplied weights and ReLU.
module {
  func.func @forward(%x: tensor<1x16xi8>, %weight: tensor<16x8xi8>) -> tensor<1x8xi32> {
    %zero = arith.constant dense<0> : tensor<1x8xi32>
    %dot = linalg.matmul
      ins(%x, %weight : tensor<1x16xi8>, tensor<16x8xi8>)
      outs(%zero : tensor<1x8xi32>) -> tensor<1x8xi32>
    %output = arith.maxsi %dot, %zero : tensor<1x8xi32>
    return %output : tensor<1x8xi32>
  }
}
