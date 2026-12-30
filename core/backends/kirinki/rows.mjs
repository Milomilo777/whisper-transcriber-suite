import { instantiate } from "./host.mjs";
self.onmessage = ({ data: { mod, memory, flags, index, threads, stack } }) => {
  const w = instantiate(mod, {
    memory,
    dispatch() {
      throw Error("Nested dispatch");
    },
  });
  w.__stack_pointer.value = stack;
  let generation = 0;
  postMessage("ready");
  for (;;) {
    while (Atomics.load(flags, 0) === generation) {
      Atomics.wait(flags, 0, generation, 100);
    }
    generation = Atomics.load(flags, 0);
    if (generation < 0) return self.close();
    w.rows(index, threads);
    Atomics.store(flags, index, generation);
    Atomics.notify(flags, index);
  }
};
