 // Adapted from Kirinki (https://github.com/Feanor-Labs/kirinki) — pgc16
 // row expansion for the SIMD port. Only decoder panels live across tokens.
struct Matrix {
  const float *x;
  TensorView weight;
  const TensorView *bias;
  const float *bias32;
  float *y;
  unsigned M;
  float *cache;
  bool prepare, add;
};
static Matrix *job;
static std::map<const void *, std::vector<float>> decoder_cache;

inline v128_t madd(v128_t x, v128_t w, v128_t y) {
#ifdef __wasm_relaxed_simd__
  return wasm_f32x4_relaxed_madd(x, w, y);
#else
  return wasm_f32x4_add(wasm_f32x4_mul(x, w), y);
#endif
}

extern "C" void rows(unsigned thread, unsigned count) {
  const auto &j = *job;
  const unsigned K = j.weight.cols(), N = j.weight.rows();
  float panel[16 * 4096], row[4096];
  for (unsigned r = thread * 16; r < N; r += count * 16) {
    auto data = j.cache ? j.cache + r * K : panel;
    if (j.prepare) {
      for (unsigned i = 0; i < 16; i++) {
        dequant_row_f32_scalar(j.weight, r + i, row);
        for (unsigned k = 0; k < K; k++)
          data[16 * k + i] = row[k];
      }
    }
    float bias[16];
    for (int i = 0; i < 16; i++)
      bias[i] = load_bias_elem(j.bias, j.bias32, r + i);
    for (unsigned m = 0; m < j.M; m += 3) {
      auto a = j.x + m * K;
      auto b = m + 1 < j.M ? a + K : a;
      auto c = m + 2 < j.M ? b + K : b;
      v128_t sums[3][4] = {};
      auto p = data;
      for (unsigned k = 0; k < K; k++, p += 16) {
        auto u = wasm_f32x4_splat(a[k]), v = wasm_f32x4_splat(b[k]), z = wasm_f32x4_splat(c[k]);
#pragma clang loop unroll(full)
        for (int i = 0; i < 4; i++) {
          auto w = wasm_v128_load(p + i * 4);
          sums[0][i] = madd(u, w, sums[0][i]);
          sums[1][i] = madd(v, w, sums[1][i]);
          sums[2][i] = madd(z, w, sums[2][i]);
        }
      }
      for (unsigned h = 0; h < 3 && m + h < j.M; h++)
        for (int i = 0; i < 4; i++) {
          auto dst = j.y + (m + h) * N + r + i * 4;
          auto sum = wasm_f32x4_add(sums[h][i], wasm_v128_load(bias + i * 4));
          wasm_v128_store(dst, j.add ? wasm_f32x4_add(sum, wasm_v128_load(dst)) : sum);
        }
    }
  }
}
#ifdef SHARED
extern "C" __attribute__((import_module("env"), import_name("dispatch"))) void dispatch();
#endif
