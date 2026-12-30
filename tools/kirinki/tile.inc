  if (N % 16 == 0 && K <= 4096) {
    Matrix work{x, weight, bias, bias_f32, y, unsigned(M), nullptr, true, accumulate};
    if (in_decoder) {
      auto &panel = decoder_cache[weight.data];
      work.prepare = panel.empty();
      if (work.prepare) panel.resize(N * K);
      work.cache = panel.data();
    }
    job = &work;
#ifdef SHARED
    dispatch();
#else
    rows(0, 1);
#endif
    return;
  }
