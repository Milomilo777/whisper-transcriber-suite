// A 20 ms energy envelope gives phrase times, never individual word times.
// Keep complete samples between cuts. The SDK stitches its own 15 s windows.
export function speech(recognize, context = null) {
  const rate = 16000, frame = 320;
  let pending = new Float32Array(), base = 0;
  return (block, done) => {
    const pcm = new Float32Array(pending.length + block.length);
    pcm.set(pending);
    pcm.set(block, pending.length);
    // Keep the floor below quiet microphones. A peak elsewhere in the file
    // must never change a pending phrase when the next block arrives.
    const threshold = 0.00003;
    const cues = [];
    let from = 0, start = -1, end = 0, quiet = Infinity, cut = 0;
    function emit(stop, forced = false) {
      if (start >= 0) {
        const clip = pcm.subarray(
          Math.max(from, start - 3200),
          Math.min(stop, end + 3200),
        );
        let text;
        if (context && start === from) {
          const joined = new Float32Array(context.audio.length + clip.length);
          joined.set(context.audio);
          joined.set(clip, context.audio.length);
          text = withoutOverlap(context.text, recognize(joined).trim());
        } else {
          text = recognize(clip).trim();
        }
        context = forced
          ? { audio: pcm.slice(stop - 2 * rate, stop), text }
          : null;
        if (text) {
          cues.push({
            text,
            forced,
            start: (base + start) / rate,
            end: (base + Math.min(end, stop)) / rate,
          });
        }
      }
      from = stop;
      start = -1;
      quiet = Infinity;
    }
    for (let i = 0; i < pcm.length; i += frame) {
      const limit = Math.min(i + frame, pcm.length);
      if (!done && limit - i < frame) break;
      let energy = 0;
      for (let samples = i; samples < limit; samples++) {
        energy += pcm[samples] ** 2;
      }
      if (energy > (limit - i) * threshold * threshold) {
        if (start < 0) start = i;
        end = limit;
      }
      if (start < 0) continue;
      const span = (limit - start) / rate;
      if (limit - end >= rate * (span >= 12 ? .16 : span >= 6 ? .4 : .8)) {
        emit(limit);
      } else if (span >= 20 && energy < quiet) {
        quiet = energy;
        cut = i;
      }
      // On continuous audio use the quietest recent frame and replay the unconsumed tail.
      if (start >= 0 && span >= 28) {
        // Decode a second beyond the quiet point and reuse two seconds on
        // the next side, so a crossing word is audible in both passes.
        const stop = Math.min(cut + rate, limit);
        emit(stop, true);
        i = stop - frame;
      }
    }
    if (done) emit(pcm.length);
    else {
      from = Math.max(
        from,
        (start < 0 ? Math.floor(pcm.length / frame) * frame : start) - 3200,
      );
    }
    pending = pcm.slice(from);
    base += from;
    return cues;
  };
}

// Only compare the text on a forced audio overlap. At a real pause even
// identical sentences are intentional. Match script units in unspaced Japanese.
function withoutOverlap(left, right) {
  const units =
    /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]|[\p{L}\p{M}\p{N}]+/gu;
  const a = Array.from(left.matchAll(units));
  const b = Array.from(right.matchAll(units));
  const cap =
    /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(right)
      ? 40
      : 12;
  for (let n = Math.min(a.length, b.length, cap); n > 0; n--) {
    if (
      a.slice(-n).every((part, i) =>
        part[0].toLowerCase() === b[i][0].toLowerCase()
      )
    ) {
      return right.slice(b[n]?.index ?? right.length);
    }
  }
  return right;
}
