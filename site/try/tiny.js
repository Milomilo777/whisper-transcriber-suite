// [model language, model file, TinyASR errors, Whisper Large v3 Turbo errors], keyed by Whisper's language name.
// Rounded errors per 100 on the same 50 read sentences (FLEURS test, Icelandic 45), TinyASR with beam 4.
// Words, or characters for the languages in `characters`. null: Whisper does not know the language.
export const languages = {
  english: ['en', 'en-ru-uk', 6, 5],
  afrikaans: ['af', 'nl-sv-no-da-is-af', 17, 31],
  amharic: ['am', 'am', 18, 121],
  arabic: ['ar', 'ar', 5, 10],
  armenian: ['hy', 'ka-hy', 7, 46],
  azerbaijani: ['az', 'tr-az', 10, 21],
  belarusian: ['be', 'be', 12, 52],
  bengali: ['bn', 'bn', 14, 88],
  bosnian: ['bs', 'bg-sr-hr-bs-sl-mk', 6, 13],
  bulgarian: ['bg', 'bg-sr-hr-bs-sl-mk', 8, 11],
  myanmar: ['my', 'my', 6, 97],
  chinese: ['zh-Hans', 'zh', 10, 9],
  croatian: ['hr', 'bg-sr-hr-bs-sl-mk', 8, 11],
  czech: ['cs', 'pl-cs-sk', 8, 11],
  danish: ['da', 'nl-sv-no-da-is-af', 17, 14],
  dutch: ['nl', 'nl-sv-no-da-is-af', 13, 7],
  estonian: ['et', 'hu-fi-et', 12, 19],
  finnish: ['fi', 'hu-fi-et', 9, 7],
  french: ['fr', 'fr-de', 9, 7],
  georgian: ['ka', 'ka-hy', 14, 103],
  german: ['de', 'fr-de', 8, 3],
  greek: ['el', 'el', 9, 12],
  gujarati: ['gu', 'gu-bn-pa-si-or-as', 19, 80],
  hebrew: ['he', 'he', 22, 30],
  hindi: ['hi', 'hi-mr-ur', 10, 31],
  hungarian: ['hu', 'hu-fi-et', 14, 15],
  icelandic: ['is', 'nl-sv-no-da-is-af', 11, 21],
  indonesian: ['id', 'id-ms', 5, 7],
  italian: ['it', 'en-es-it-pt', 5, 3],
  japanese: ['ja', 'ja', 7, 5],
  kannada: ['kn', 'ta-te-kn-ml', 17, 70],
  kazakh: ['kk', 'kk-ky', 12, 20],
  khmer: ['km', 'en-km', 8, 93],
  korean: ['ko', 'ko', 4, 4],
  kyrgyz: ['ky', 'kk-ky', 11, null],
  lao: ['lo', 'th-lo', 13, 135],
  latvian: ['lv', 'lt-lv', 6, 20],
  lithuanian: ['lt', 'lt-lv', 10, 26],
  macedonian: ['mk', 'bg-sr-hr-bs-sl-mk', 6, 20],
  malay: ['ms', 'id-ms', 9, 7],
  malayalam: ['ml', 'ta-te-kn-ml', 20, 98],
  marathi: ['mr', 'hi-mr-ur', 19, 81],
  mongolian: ['mn', 'mn', 14, 94],
  norwegian: ['no-Bokmål', 'nl-sv-no-da-is-af', 14, 11],
  persian: ['fa', 'fa', 7, 20],
  polish: ['pl', 'pl-cs-sk', 9, 7],
  portuguese: ['pt', 'en-es-it-pt', 6, 4],
  punjabi: ['pa', 'gu-bn-pa-si-or-as', 18, 89],
  romanian: ['ro', 'ro-sq', 12, 12],
  russian: ['ru', 'en-ru-uk', 8, 6],
  serbian: ['sr', 'bg-sr-hr-bs-sl-mk', 7, 12],
  slovak: ['sk', 'pl-cs-sk', 6, 10],
  slovenian: ['sl', 'bg-sr-hr-bs-sl-mk', 12, 23],
  spanish: ['es', 'en-es-it-pt', 5, 3],
  swedish: ['sv', 'nl-sv-no-da-is-af', 15, 9],
  tajik: ['tg', 'tg', 9, 126],
  tamil: ['ta', 'ta-te-kn-ml', 25, 68],
  telugu: ['te', 'ta-te-kn-ml', 20, 83],
  thai: ['th', 'th-lo', 11, 15],
  turkish: ['tr', 'tr-az', 6, 6],
  ukrainian: ['uk', 'en-ru-uk', 7, 6],
  urdu: ['ur', 'hi-mr-ur', 14, 22],
  vietnamese: ['vi', 'vi', 6, 10],
};

export const characters = new Set(['myanmar', 'chinese', 'japanese', 'khmer', 'korean', 'lao', 'thai']);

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
    // The Japanese model ends a phrase with two full stops.
    const part = word.text.trim().replace('\u3002.', '\u3002');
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
