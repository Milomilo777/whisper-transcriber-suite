// Transcript formats for /try/: Whisper chunks -> cues -> SRT / VTT. Pure functions (tested with Node).

export function stamp(sec, sep) {
  const ms = Math.max(0, Math.round((sec || 0) * 1000));
  const h = Math.floor(ms / 3600000), m = Math.floor(ms / 60000) % 60, s = Math.floor(ms / 1000) % 60;
  const pad = (n, w = 2) => String(n).padStart(w, '0');
  return `${pad(h)}:${pad(m)}:${pad(s)}${sep}${pad(ms % 1000, 3)}`;
}

// chunks: [{timestamp: [start, end], text}] from the pipeline. The last chunk's end can be null: use the next
// start, the audio length, or start + 2 s. Aim for 0.2 s unless the recording ends sooner.
export function cues(chunks, duration) {
  const out = [];
  chunks.forEach((c, i) => {
    const text = (c.text || '').trim();
    if (!text) return;
    const [a, b] = c.timestamp || [];
    const next = chunks[i + 1] && chunks[i + 1].timestamp ? chunks[i + 1].timestamp[0] : null;
    let start = Math.max(0, a || 0);
    // Keep the words even if the model placed them at or beyond the final millisecond.
    if (duration && Math.round(start * 1000) >= Math.round(duration * 1000)) {
      start = Math.max(0, duration - 0.2);
      const previous = out[out.length - 1];
      if (previous && previous.end > start) {
        const unspaced = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Thai}]/u;
        const attach = /^[\p{Pe}\p{Pf}\p{Po}'’]/u.test(text)
          || (unspaced.test(previous.text.slice(-2)) && unspaced.test(text.slice(0, 2)));
        previous.text += (/^\s/u.test(c.text) || !attach ? ' ' : '') + text;
        previous.end = duration;
        return;
      }
    }
    const end = Math.max(b ?? next ?? (duration || start + 2), start + 0.2);
    out.push({ start, end: duration ? Math.min(end, duration) : end, text });
  });
  return out;
}

// Whisper's segment timestamps in the browser are coarse (one cue can span 30 s). Split a long cue at
// sentence ends, then commas, then spaces, into pieces of at most maxChars, and share its time by length.
export function splitLong(list, maxChars = 84) {
  const out = [];
  for (const c of list) {
    if (c.text.length <= maxChars) { out.push(c); continue; }
    const pieces = [];
    let rest = c.text;
    while (rest.length > maxChars) {
      const head = rest.slice(0, maxChars + 1);
      let cut = -1;
      for (const re of [/[.!?。！？]\s/g, /[,;:،，、]\s/g, /\s/g]) {
        let m;
        while ((m = re.exec(head)) !== null) cut = m.index + m[0].length;
        if (cut > maxChars / 3) break;
        cut = -1;
      }
      if (cut <= 0) {
        cut = maxChars;
        // A hard cut must not separate the two UTF-16 units of a single character.
        if (rest.codePointAt(cut - 1) > 0xffff) cut = cut === 1 ? 2 : cut - 1;
      }
      pieces.push(rest.slice(0, cut).trim());
      rest = rest.slice(cut).trim();
    }
    if (rest) pieces.push(rest);
    const total = pieces.reduce((n, p) => n + p.length, 0);
    const first = out.length;
    let t = c.start;
    for (const [i, p] of pieces.entries()) {
      const end = i === pieces.length - 1 ? c.end : t + (c.end - c.start) * (p.length / total);
      if (Math.round(end * 1000) <= Math.round(t * 1000)) {
        // Keep the original cue if the format cannot represent every piece in milliseconds.
        out.length = first;
        out.push(c);
        break;
      }
      out.push({ start: t, end, text: p });
      t = end;
    }
  }
  return out;
}

export function toSrt(list) {
  return list.map((c, i) => `${i + 1}\n${stamp(c.start, ',')} --> ${stamp(c.end, ',')}\n${c.text}\n`).join('\n');
}

export function toVtt(list) {
  return 'WEBVTT\n\n' + list.map((c) => {
    const text = c.text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
    return `${stamp(c.start, '.')} --> ${stamp(c.end, '.')}\n${text}\n`;
  }).join('\n');
}
