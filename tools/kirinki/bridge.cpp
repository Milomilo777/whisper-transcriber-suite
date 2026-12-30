#include "global_runner.h"
using namespace kirinki;
namespace kirinki {
uint32_t compiled_isa_flags() noexcept { return 0; }
uint32_t detected_isa_flags() noexcept { return 0; }
uint32_t active_isa_flags(uint32_t) noexcept { return 0; }
int32_t default_threads_for_workload(int32_t, WorkloadProfile) noexcept {
  return 1;
}
ThreadPool::ThreadPool(int32_t, bool) {}
ThreadPool::~ThreadPool() = default;
void ThreadPool::parallel_for_raw(int64_t n, int64_t, TaskFn f, void *ctx) {
  f(0, n, 0, ctx);
}
} // namespace kirinki
GlobalRunner runner;
std::string result;
extern "C" int init(void *p, size_t n) {
  KbinFile file;
  auto status = KbinFile::open_memory(p, n, false, file, &result);
  if (status)
    return status;
  return runner.init(std::move(file), kirinki_config_default(), &result);
}
extern "C" const char *output() { return result.c_str(); }
extern "C" int decode(float *pcm, size_t n, int lang) {
  GlobalRunResult r;
  auto opts = kirinki_global_options_default();
  opts.language = static_cast<kirinki_language_t>(lang);
  opts.mode = KIRINKI_MODE_VERBATIM;
  auto status = runner.transcribe(pcm, n, opts, r, &result);
  if (!status)
    result = std::move(r.text);
  return status;
}
