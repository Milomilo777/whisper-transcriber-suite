// Rounded errors per 100 on read speech. Our FLEURS samples (30 clips, Persian 100)
// use beam 4. Other rows use the FLEURS column of dkaraush/tinyasr at 39021c5.
// Chinese, Japanese and Korean use character errors. English uses the group we measured.
export const languages = {
  english: ['en', 'en-es-it-pt', 10, true],
  arabic: ['ar', 'ar', 6, true],
  chinese: ['zh-Hans', 'zh', 9, true],
  french: ['fr', 'fr-de', 9],
  german: ['de', 'fr-de', 8, true],
  hindi: ['hi', 'hi-mr-ur', 10],
  indonesian: ['id', 'id-ms', 6],
  italian: ['it', 'en-es-it-pt', 5],
  japanese: ['ja', 'ja', 8],
  korean: ['ko', 'ko', 6],
  persian: ['fa', 'fa', 7, true],
  portuguese: ['pt', 'en-es-it-pt', 7],
  russian: ['ru', 'en-ru-uk', 5],
  spanish: ['es', 'en-es-it-pt', 6],
  turkish: ['tr', 'tr-az', 8, true],
  vietnamese: ['vi', 'vi', 7],
};

// () -> v128 using i32.const 0, i8x16.splat and optionally i8x16.relaxed_swizzle.
export function supportsSimd(relaxed = false) {
  const vector = [65, 0, 253, 15];
  const body = [0, ...vector];
  if (relaxed) body.push(...vector, 253, 128, 2);
  body.push(11);
  return WebAssembly.validate(new Uint8Array([
    0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0,
    10, body.length + 2, 1, body.length, ...body,
  ]));
}

// Group timed words at pauses or sentence boundaries, respecting joined script units.
export function transcript(words, duration) {
  const chunks = [];
  let text = '', line = '', start = 0, end = 0;
  function flush() {
    if (line) chunks.push({ text: line, timestamp: [start, end] });
    line = '';
  }
  for (const word of words) {
    const part = word.text.trim();
    if (!part) continue;
    // The shared subtitle formatter extends cues to 200 ms. Keep faster words together.
    if (line && word.start >= start + 0.2 && word.start < duration &&
        (word.start - end > 0.65 || word.end - start > 6 ||
        line.length + part.length >= 84 || /[.!?؟。！？]$/u.test(line))) flush();
    if (!line) start = word.start;
    end = Math.min(duration, word.end);
    line += (line && !word.join ? ' ' : '') + part;
    text += (text && !word.join ? ' ' : '') + part;
  }
  flush();
  // A word can be just one 40 ms frame. Extend into silence, never over the next cue.
  chunks.forEach(({ timestamp: t }, i) => {
    const next = chunks[i + 1]?.timestamp[0] ?? duration;
    t[1] = Math.min(next, Math.max(t[1] + 0.25, t[0] + 1));
  });
  return { text, chunks };
}
