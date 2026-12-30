// The isolated Deno host retains the verified buffer until shutdown.
#include "global_runner.h"
#include "lang.inc"
#include <cmath>
#include <cstring>
using namespace kirinki;
static std::unique_ptr<GlobalRunner> runner;
static std::string result;
#ifdef __x86_64__
extern "C" bool fast_cpu();
extern "C" void clear_panels();
#else
static bool fast_cpu() { return true; } // SDK dispatches NEON on arm64.
static void clear_panels() {}
#endif
extern "C" KIRINKI_API int boot(void *p, unsigned n, unsigned threads) try {
  if (!fast_cpu())
    return -1;
  if (runner || n != 138551104 || !p || threads < 1 || threads > 8)
    return -1;
  KbinFile file;
  auto status = KbinFile::open_memory(p, n, false, file, &result);
  if (status)
    return status;
  auto c = kirinki_config_default();
  c.num_threads = threads;
  runner = std::make_unique<GlobalRunner>();
  auto init = runner->init(std::move(file), c, &result);
  if (init)
    runner.reset();
  return init;
} catch (...) {
  runner.reset();
  clear_panels();
  return -1;
}
extern "C" KIRINKI_API void shutdown_asr() {
  runner.reset();
  clear_panels();
}
extern "C" KIRINKI_API int recognize(float *pcm, unsigned n, int lang,
                                     char *dst, unsigned cap) try {
  if (!runner || !pcm || !dst || !n || n > 960000 || lang < 1 || lang > 10 ||
      lang == 8)
    return -1;
  for (unsigned i = 0; i < n; i++)
    if (!std::isfinite(pcm[i]) || fabs(pcm[i]) > 16)
      return -1;
  GlobalRunResult r;
  auto opts = kirinki_global_options_default();
  opts.language = static_cast<kirinki_language_t>(lang);
  opts.mode = KIRINKI_MODE_VERBATIM;
  auto status = runner->transcribe(pcm, n, opts, r, &result);
  if (status || r.text.size() > cap)
    return -1;
  memcpy(dst, r.text.data(), r.text.size());
  return (int)r.text.size();
} catch (...) {
  return -1;
}
