if (M >= 4 && K % 4 == 0) {
  // Pack sixteen time steps per tile; reuse each weight across all lanes.
  std::vector<float> packed(((M + 15) / 16) * 16 * K);
  for (int m = 0; m < M; m++)
    for (unsigned j = 0; j < K; j++)
      packed[(m / 16 * K + j) * 16 + m % 16] = x[m * K + j];
  std::vector<float> row(K);
  for (unsigned r = 0; r < N; r++) {
    dequant_row_f32_scalar(weight, r, row.data());
    float bias_value = load_bias_elem(bias, bias_f32, r);
    for (int m = 0; m < M; m += 16) {
      auto a = wasm_f32x4_splat(0), b = a, c = a, d = a;
      auto p = packed.data() + m * K;
      for (unsigned j = 0; j < K; j++, p += 16) {
        auto w = wasm_f32x4_splat(row[j]);
        a = wasm_f32x4_add(a, wasm_f32x4_mul(w, wasm_v128_load(p)));
        b = wasm_f32x4_add(b, wasm_f32x4_mul(w, wasm_v128_load(p + 4)));
        c = wasm_f32x4_add(c, wasm_f32x4_mul(w, wasm_v128_load(p + 8)));
        d = wasm_f32x4_add(d, wasm_f32x4_mul(w, wasm_v128_load(p + 12)));
      }
      float v[16];
      wasm_v128_store(v, a);
      wasm_v128_store(v + 4, b);
      wasm_v128_store(v + 8, c);
      wasm_v128_store(v + 12, d);
      for (int i = 0; i < 16 && m + i < M; i++) {
        auto &dst = y[(m + i) * N + r];
        dst = (accumulate ? dst : 0) + v[i] + bias_value;
      }
    }
  }
  return;
}
