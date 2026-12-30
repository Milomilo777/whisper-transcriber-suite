// Adapted from Kirinki (https://github.com/Feanor-Labs/kirinki) — expand each
// group once. Each task owns 16 output channels. The 192-column tile fits in
// L1.

static std::map<const void *, std::vector<uint16_t>> compact;
extern "C" void clear_panels() { compact.clear(); }
extern "C" bool fast_cpu() {
  unsigned a, b, c, d;
  __cpuid(1, a, b, c, d);
  return (c & (1u << 29)) && __builtin_cpu_supports("avx2") &&
         __builtin_cpu_supports("fma");
}
__attribute__((target("avx512f,avx512vnni"))) static void
wide(const float *x, const uint16_t *p, unsigned K, float *out) {
  auto sum = _mm512_setzero_ps();
  for (unsigned k = 0; k < K; k++) {
    auto weights =
        _mm512_cvtph_ps(_mm256_loadu_si256((const __m256i *)(p + 16 * k)));
    sum = _mm512_fmadd_ps(_mm512_set1_ps(x[k]), weights, sum);
  }
  _mm512_storeu_ps(out, sum);
}
__attribute__((target("avx2,fma,f16c"))) static void
panel(const float *x, const TensorView &w, const TensorView *bias,
      const float *f, float *y, unsigned M, unsigned r, uint16_t *p,
      bool fresh) {
  unsigned K = w.cols();
  if (fresh) {
    uint16_t row[4096];
    for (unsigned i = 0; i < 16; i++) {
      if (w.dtype() == KBIN_DTYPE_FP16)
        memcpy(row, w.fp16() + (r + i) * K, K * 2);
      else
        dequant_row_lut_f16_scalar(w, r + i, row);
      for (unsigned k = 0; k < K; k++)
        p[k * 16 + i] = row[k];
    }
  }
  if (M == 1) {
    // Preserve the original FP32 accumulation order. Integer dot products
    // would require rounding activations and a separate accuracy study.
    if (__builtin_cpu_supports("avx512vnni") &&
        __builtin_cpu_supports("avx512f")) {
      wide(x, p, K, y + r);
      for (unsigned i = 0; i < 16; i++)
        y[r + i] += load_bias_elem(bias, f, r + i);
      return;
    }
    auto a = _mm256_setzero_ps(), b = a;
    for (unsigned k = 0; k < K; k++) {
      auto v = _mm256_set1_ps(x[k]);
      a = _mm256_fmadd_ps(
          v, _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(p + 16 * k))),
          a);
      b = _mm256_fmadd_ps(
          v,
          _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(p + 16 * k + 8))),
          b);
    }
    float tmp[16];
    _mm256_storeu_ps(tmp, a);
    _mm256_storeu_ps(tmp + 8, b);
    for (unsigned i = 0; i < 16; i++) {
      float v = tmp[i] + load_bias_elem(bias, f, r + i);
      y[r + i] = v;
    }
    return;
  }
  float bs[16];
  for (int i = 0; i < 16; i++)
    bs[i] = load_bias_elem(bias, f, r + i);
  unsigned N = w.rows();
  constexpr unsigned block = 192;
  alignas(64) float tile[block * 16];
  for (unsigned from = 0; from < K; from += block) {
    const unsigned limit = std::min(block, K - from);
    for (unsigned i = 0; i < limit * 16; i += 8)
      _mm256_store_ps(tile + i, _mm256_cvtph_ps(_mm_loadu_si128(
                                    (const __m128i *)(p + from * 16 + i))));
    for (unsigned m = 0; m < M;) {
      unsigned n = M - m >= 6 ? 6 : 1;
      __m256 a[6] = {}, b[6] = {};
      if (from) {
        for (unsigned h = 0; h < n; h++) {
          float *dst = y + (m + h) * N + r;
          a[h] = _mm256_loadu_ps(dst);
          b[h] = _mm256_loadu_ps(dst + 8);
        }
      }
      if (n == 6) {
        for (unsigned k = 0; k < limit; k++) {
          auto wa = _mm256_load_ps(tile + 16 * k),
               wb = _mm256_load_ps(tile + 16 * k + 8);
#pragma unroll
          for (unsigned h = 0; h < 6; h++) {
            auto u = _mm256_set1_ps(x[(m + h) * K + from + k]);
            a[h] = _mm256_fmadd_ps(u, wa, a[h]);
            b[h] = _mm256_fmadd_ps(u, wb, b[h]);
          }
        }
      } else {
        for (unsigned k = 0; k < limit; k++) {
          auto u = _mm256_set1_ps(x[m * K + from + k]);
          a[0] = _mm256_fmadd_ps(u, _mm256_load_ps(tile + 16 * k), a[0]);
          b[0] = _mm256_fmadd_ps(u, _mm256_load_ps(tile + 16 * k + 8), b[0]);
        }
      }
      for (unsigned h = 0; h < n; h++) {
        float *dst = y + (m + h) * N + r;
        auto v =
            from + limit < K ? a[h] : _mm256_add_ps(a[h], _mm256_loadu_ps(bs));
        auto u = from + limit < K
                     ? b[h]
                     : _mm256_add_ps(b[h], _mm256_loadu_ps(bs + 8));
        _mm256_storeu_ps(dst, v);
        _mm256_storeu_ps(dst + 8, u);
      }
      m += n;
    }
  }
}

static bool packed(const float *x, const TensorView &weight,
                   const TensorView *bias, const float *bias_f32, float *y,
                   int M, ThreadPool *pool, bool accumulate) {
  const unsigned N = weight.rows(), K = weight.cols();
  if (accumulate || N % 16 || K > 4096 ||
      !(weight.dtype() == KBIN_DTYPE_FP16 || kbin_dtype_is_lut(weight.dtype())))
    return false;
  auto &fp = compact[weight.data];
  bool fresh = fp.empty();
  if (fresh)
    fp.resize(size_t(N) * K);
  parallel_for(pool, N / 16, 1, [&](int64_t a, int64_t b, int32_t) {
    for (int64_t i = a; i < b; i++)
      panel(x, weight, bias, bias_f32, y, M, i * 16, fp.data() + 16 * i * K,
            fresh);
  });
  return true;
}
