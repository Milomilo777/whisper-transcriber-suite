// /try/: pick a file, decode it to 16 kHz mono here, and let try-worker.js transcribe it in the browser.
// Privacy rule (tested by the site tests): this file makes no network request; the audio only goes to the worker.
import { cues, splitLong, toSrt, toVtt } from './try-format.js?v=20261212b';

import { characters, languages, supportsSimd } from './tiny.js?v=20261228a';

const card = document.querySelector('[data-try]');
const fileInput = document.querySelector('[data-file]');
const drop = document.querySelector('[data-drop]');
const fileInfo = document.querySelector('[data-file-info]');
const runBtn = document.querySelector('[data-run]');
const langSel = document.querySelector('[data-language]');
const progressBox = document.querySelector('[data-progress]');
const bar = document.querySelector('[data-bar]');
const statusLine = document.querySelector('[data-status]');
const errorBox = document.querySelector('[data-error]');
const resultBox = document.querySelector('[data-result]');
const activeLimit = document.querySelector('[data-active-limit]');
const defaultDownload = document.querySelector('[data-default-download]');
const resultDownload = document.querySelector('[data-result-download]');
const lengthDownload = document.querySelector('[data-length-download]');
const textOut = document.querySelector('[data-text]');
const netWarn = document.querySelector('[data-net-warn]');
const modelInfo = document.querySelector('[data-model-info]');
const langNote = document.querySelector('[data-lang-note]');
const awakeNote = document.querySelector('[data-awake]');
const tinyRadio = document.querySelector('input[name="model"][value="tinyasr"]');
// Also works with the previous static HTML while translated pages roll out.
// FLEURS, 50 clips per language. Try uses 110M for English and Global elsewhere.
const rates = {en: 8.9, es: 3.3, fr: 6.1, de: 4.5, it: 3.3, pt: 4.9, pl: 10.5, ja: 6.0, ko: 3.4};
const kirinkiRadio = document.querySelector('input[name="model"][value="kirinki"]') || document.createElement('input');
let preferred = '';
try { preferred = localStorage.getItem('try-small-model') || ''; } catch { /* session only */ }
const stop = document.createElement('button');
const lighter = document.createElement('button');
const fallback = document.querySelector('[data-fallback]');
const smallRadio = document.querySelector('input[name="model"][value="small"]');
const largeRadio = document.querySelector('input[name="model"][value="large"]');
const largeNote = document.querySelector('[data-large-note]');
const removeBtn = document.querySelector('[data-remove-models]');
const removeNote = document.querySelector('[data-remove-note]');

// Words this script writes, translated per page (tools/site_i18n.py fills #i18n-strings); {name} marks a value.
const STRINGS = (() => {
  try { return JSON.parse(document.getElementById('i18n-strings').textContent); } catch (e) { return {}; }
})();
function t(s, vars = {}) {
  return (STRINGS[s] || s).replace(/\{(\w+)\}/g, (all, k) => (k in vars ? String(vars[k]) : all));
}

const SIZES = { small: '250 MB', large: '730 MB' };
const MODEL_IDS = {
  small: 'onnx-community/whisper-small',
  large: 'onnx-community/whisper-large-v3-turbo_timestamped',
};
// Every model this page ever downloaded, so "Remove downloaded models" also clears the ones it no longer offers.
const ALL_MODEL_IDS = [...Object.values(MODEL_IDS), 'onnx-community/whisper-tiny', 'onnx-community/whisper-base',
  'armantee/whisper-base-persian-onnx'];
// Languages Small gets badly wrong: say so, and point to Large and the desktop app.
const WEAK = new Set(['persian', 'arabic', 'hindi', 'korean', 'turkish', 'vietnamese', 'chinese']);
const PHONE = window.matchMedia('(pointer: coarse)').matches;
const MAX_SECONDS = (PHONE ? 5 : 10) * 60;

let file = null;
let selection = 0;
let duration = 0;
let chunks = [];
let worker = null;
let awaitingReply = false;
let busy = false;
let largeOk = false;
let removing = false;
let started = 0;
let tick = 0;
let wakeLock = null;
let wakeRequest = 0;
let hiddenAt = 0;

function show(el, on) { el.hidden = !on; }
function showDownload(state) {
  // Cached pages can still have the old desktop panel without these hooks.
  if (defaultDownload) show(defaultDownload, state === 'default');
  if (resultDownload) show(resultDownload, state === 'result');
  if (lengthDownload) show(lengthDownload, state === 'length');
  show(resultBox, state === 'result');
}

function setError(text) {
  showDownload('default');
  errorBox.textContent = text;
  show(errorBox, Boolean(text));
}

function model() {
  return document.querySelector('input[name="model"]:checked').value;
}

// Phones pause a page whose screen turns off, and the transcription with it: keep the screen on while it runs.
function screenNote() {
  awakeNote.textContent = wakeLock
    ? t('The screen stays on while this runs. Keep this page open until it finishes.')
    : t('Keep this page open and the screen on until it finishes: a phone pauses pages in the background.');
}

async function keepAwake() {
  if (!busy || wakeLock || !('wakeLock' in navigator) || document.hidden) return;
  const request = ++wakeRequest;
  try {
    const lock = await navigator.wakeLock.request('screen');
    if (request !== wakeRequest || !busy || document.hidden) {
      await lock.release();
      return;
    }
    if (lock.released) return;
    wakeLock = lock;
    screenNote();
    lock.addEventListener('release', () => {
      if (wakeLock !== lock) return;
      wakeLock = null;
      screenNote();
    });
  } catch (e) { /* refused (battery saver): the note still asks to keep the page open */ }
}

function letSleep() {
  wakeRequest++;
  if (wakeLock) wakeLock.release().catch(() => {});
  wakeLock = null;
}

function onVisibility() {
  if (!busy) return;
  if (document.hidden) {
    hiddenAt = Date.now();
    letSleep();
    return;
  }
  keepAwake();  // the browser drops the lock when the page is hidden
  if (hiddenAt) {
    awakeNote.textContent = t('This page was in the background for {time}. A phone may pause a page in the background; '
      + 'the transcription goes on now. Keep this page open until it finishes.', { time: minutes((Date.now() - hiddenAt) / 1000) });
    hiddenAt = 0;
  }
}

// A language no model here can write leaves the checked model disabled.
function allowRun() {
  runBtn.disabled = !file || busy || removing || Boolean(document.querySelector('input[name="model"]:checked').disabled);
}

// Name the languages in the page's language and sort them; the HTML text stays where the browser has no name.
function nameLanguages() {
  const locale = document.documentElement.lang || 'en';
  const options = [...document.querySelectorAll('[data-language] option')];
  try {
    // An unknown page language would give names in the browser's own language.
    if (Intl.DisplayNames.supportedLocalesOf(locale).length) {
      const names = new Intl.DisplayNames(locale, { type: 'language', fallback: 'none' });
      for (const option of options) {
        const name = names.of(languages[option.value][0].split('-')[0]);
        if (name) option.textContent = name[0].toLocaleUpperCase(locale) + name.slice(1);
      }
    }
  } catch { /* An old browser keeps the names in the HTML. */ }
  const chosen = langSel.value;
  options.sort((a, b) => a.textContent.localeCompare(b.textContent, locale)).forEach((option) => langSel.append(option));
  langSel.value = chosen;
}

function smallChoice() {
  const code = languages[langSel.value]?.[0];
  const english = code === 'en';
  const label = kirinkiRadio.closest('label');
  const title = ' Kirinki · Feanor Labs · ' + (english ? '76 MB' : '133 MB');
  if (label.textContent !== title) label.replaceChildren(kirinkiRadio, title);
  const memory = navigator.deviceMemory;
  const eligible = Object.hasOwn(rates, code);
  const limited = memory ? memory <= 2 : PHONE;
  kirinkiRadio.closest('label').hidden = !eligible;
  if (kirinkiRadio.checked || tinyRadio.checked) {
    (eligible && !limited && preferred !== 'tinyasr' ? kirinkiRadio : tinyRadio).checked = true;
  }
  return eligible && !limited;
}

function languageNote() {
  const row = Object.hasOwn(languages, langSel.value) && languages[langSel.value];
  const tinyOk = Boolean(row && supportsSimd() && globalThis.DecompressionStream && globalThis.crypto?.subtle);
  const whisperOk = !row || row[3] !== null;
  const fits = smallChoice();
  kirinkiRadio.disabled = busy || !tinyOk || !fits;
  if (!tinyOk && kirinkiRadio.checked) tinyRadio.checked = true;
  tinyRadio.disabled = busy || !tinyOk;
  smallRadio.disabled = busy || !whisperOk;
  largeRadio.disabled = busy || !whisperOk || !largeOk;
  if (!tinyOk && whisperOk && tinyRadio.checked) smallRadio.checked = true;
  if (tinyOk && !whisperOk) tinyRadio.checked = true;
  show(fallback, !tinyOk && whisperOk);
  allowRun();
  const missing = whisperOk ? ''
    : t('Whisper does not support {language}.', { language: langSel.selectedOptions[0].textContent });
  if (model() === 'kirinki' && tinyOk) {
    const n = rates[row[0]].toLocaleString(document.documentElement.lang || 'en');
    langNote.textContent = (characters.has(langSel.value)
      ? t('About {n} errors per 100 characters', {n}) : t('About {n} errors per 100 words', {n}))
      + ' · ' + t('Read speech') + ' (FLEURS) · ' + t('Our test');
    show(langNote, true);
    return;
  }
  if (model() === 'tinyasr' && tinyOk) {
    const [, , n, turbo] = row;
    const number = (value) => value.toLocaleString(document.documentElement.lang || 'en');
    const vars = { n: number(n) };
    const rate = characters.has(langSel.value)
      ? t('About {n} errors per 100 characters', vars)
      : t('About {n} errors per 100 words', vars);
    langNote.textContent = rate + (whisperOk ? ` (\u2066Whisper Large v3 Turbo: ${number(turbo)}\u2069)` : '')
      + ' · ' + t('Read speech') + ' (FLEURS) · ' + t('Our test')
      + (langSel.value === 'persian' ? '. ' + t('About 20 per 100 in media speech.') : '')
      + (missing && '. ' + missing);
    show(langNote, true);
    return;
  }
  // the option's own text, so a translated page names the language in its own words
  const name = WEAK.has(langSel.value) && langSel.selectedOptions[0] ? langSel.selectedOptions[0].textContent : '';
  const text = name && model() === 'small'
    ? t('Small makes many mistakes in {language}. Pick Large for a much better result, or use the free desktop app.',
      { language: name })
    : missing;
  langNote.textContent = text;
  show(langNote, Boolean(text));
}

// Large needs WebGPU: without it the option stays visible but cannot be picked, and says why.
async function checkLarge() {
  largeRadio.disabled = true;
  if (largeRadio.checked) smallRadio.checked = true;
  try {
    largeOk = Boolean(navigator.gpu && await navigator.gpu.requestAdapter());
  } catch (e) { /* no adapter */ }
  show(largeNote, !largeOk);
}

async function removeModels() {
  if (busy || removing) return;
  removing = true;
  if (worker) worker.terminate();
  worker = null;
  removeBtn.disabled = runBtn.disabled = true;
  let n = 0;
  let failed = false;
  try {
    const cached = await caches.open('kirinki');
    const present = (await cached.keys()).length > 0;
    if (await caches.delete('kirinki')) n += Number(present);
    else if (present) failed = true;
  } catch { failed = true; }
  try {
    const tiny = await caches.open('tinyasr');
    const count = (await tiny.keys()).length;
    if (await caches.delete('tinyasr')) n += count;
    else if (count) failed = true;
  } catch { failed = true; }
  try {
    const cache = await caches.open('transformers-cache');
    for (const r of await cache.keys()) {
      if (!ALL_MODEL_IDS.some((id) => r.url.includes(`/${id}/`))) continue;
      try {
        if (await cache.delete(r)) n += 1;
        else failed = true;
      } catch (e) { failed = true; }
    }
  } catch (e) { failed = true; }
  removing = false;
  allowRun();
  removeNote.textContent = failed ? t('Could not remove all model files. Try again.')
    : n ? t('Model files removed from this browser: {n}.', { n })
    : t('No downloaded model was found in this browser.');
  show(removeNote, true);
  cacheNote();
}

function minutes(sec) {
  const rounded = Math.round(sec);
  return `${Math.floor(rounded / 60)}:${String(rounded % 60).padStart(2, '0')}`;
}

function mediaDuration(f) {
  // Read the length from the file's header via a media element, before decoding the whole file.
  return new Promise((resolve) => {
    const el = document.createElement(f.type.startsWith('video') ? 'video' : 'audio');
    const url = URL.createObjectURL(f);
    el.preload = 'metadata';
    el.onloadedmetadata = () => { URL.revokeObjectURL(url); resolve(el.duration); };
    el.onerror = () => { URL.revokeObjectURL(url); resolve(NaN); };
    el.src = url;
  });
}

function refuseLength(seconds) {
  file = null;
  fileInfo.textContent = '';
  setError(t('This file is {length} long. The limit here is {max} minutes.',
    { length: minutes(Math.ceil(seconds)), max: MAX_SECONDS / 60 }));
  showDownload('length');
}

async function pick(f) {
  if (busy) return;  // Downloads use the running file's name and duration.
  const current = ++selection;
  setError('');
  file = null;
  fileInfo.textContent = '';
  runBtn.disabled = true;
  if (!f) return;
  const d = await mediaDuration(f);
  if (current !== selection) return;
  if (Number.isFinite(d) && d > MAX_SECONDS) {
    refuseLength(d);
    return;
  }
  file = f;
  duration = Number.isFinite(d) ? d : 0;
  fileInfo.textContent = `${f.name}${duration ? ` (${minutes(duration)})` : ''}`;
  allowRun();
}

async function decode(f) {
  const ctx = new AudioContext({ sampleRate: 16000 });
  try {
    const buf = await ctx.decodeAudioData(await f.arrayBuffer());
    if (buf.duration > MAX_SECONDS + 1) return { audio: null, seconds: buf.duration };
    const out = new Float32Array(buf.length);
    for (let c = 0; c < buf.numberOfChannels; c++) {
      const ch = buf.getChannelData(c);
      for (let i = 0; i < ch.length; i++) out[i] += ch[i] / buf.numberOfChannels;
    }
    return { audio: out, seconds: buf.duration };
  } finally {
    ctx.close();
  }
}

function save(kind) {
  const base = (file ? file.name.replace(/\.[^.]+$/, '') : 'transcript') || 'transcript';
  const body = kind === 'srt' ? toSrt(splitLong(cues(chunks, duration))) : kind === 'vtt' ? toVtt(splitLong(cues(chunks, duration))) : textOut.value + '\n';
  const type = kind === 'vtt' ? 'text/vtt' : kind === 'srt' ? 'application/x-subrip' : 'text/plain';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([body], { type: `${type};charset=utf-8` }));
  a.download = `${base}.${kind}`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

function finish() {
  show(stop,false);
  show(lighter,false);
  if (worker?.tiny) {
    worker.terminate();
    worker = null;
  }
  busy = false;
  langSel.disabled = false;
  languageNote();
  awaitingReply = false;
  fileInput.disabled = false;
  hiddenAt = 0;
  letSleep();
  clearInterval(tick);
  cacheNote();
}

const files = new Map();  // model file -> [loaded, total]: the download progress of this run's model

function onMessage(event) {
  const m = event.data || {};
  if (m.type === 'slow') {
    show(lighter,true);
  } else if (m.type === 'download') {
    show(progressBox, true);
    files.set(m.file, [m.loaded, m.total]);
    let loaded = 0, total = 0;
    files.forEach(([l, t]) => { loaded += l; total += t; });
    bar.max = total;
    bar.value = loaded;
    // The pipeline reports progress for both network transfers and cached files.
    statusLine.textContent = t('Preparing the speech model…')
      + ` ${Math.round(loaded / 1048576)} / ${Math.round(total / 1048576)} MB`;
  } else if (m.type === 'position') {
    bar.max = duration;
    bar.value = m.seconds;
  } else if (m.type === 'transcribing') {
    bar.removeAttribute('value');
    started = Date.now();
    const say = () => {
      statusLine.textContent = t('Transcribing in this browser… {time} so far (it can take about as long as the audio, '
        + 'or longer on a phone).', { time: minutes((Date.now() - started) / 1000) });
    };
    say();
    clearInterval(tick);
    tick = setInterval(say, 1000);
  } else if (m.type === 'done') {
    chunks = m.chunks;
    textOut.value = (m.text || '').trim();
    show(progressBox, false);
    statusLine.textContent = '';
    finish();
    if (textOut.value) showDownload('result');
    else setError(t('No speech was found in this file.'));
  } else if (m.type === 'error') {
    show(progressBox, false);
    statusLine.textContent = '';
    if (model() === 'kirinki') {
      preferred = 'tinyasr';
      tinyRadio.checked = true;
      if (m.code === 'memory') {
        finish();
        run();
        return;
      }
      setError(t('Kirinki · Feanor Labs could not run. Try TinyASR · Telegram (33–42 MB).'));
      finish();
      return;
    }
    setError(m.code === 'tinyasr' ? t('TinyASR failed. Check your connection or try Whisper Small.')
      : m.code === 'no-webgpu' ? t('This browser has no WebGPU, which the Large model needs. Pick Small.')
      : t('It did not work in this browser: {error}. The desktop app handles this file.', { error: m.message }));
    finish();
  }
}

function workerStopped(e) {
  const tiny = worker?.tiny;
  if (worker) worker.terminate();
  worker = null;
  // A cached worker can also stop while idle or while the next file is still being decoded.
  if (awaitingReply) onMessage({ data: { type: 'error', code: tiny ? 'tinyasr' : '', message: e?.message || t('the worker stopped') } });
}

async function run() {
  if (!file || busy || removing) return;
  const selectedModel = model();
  const language = langSel.value;
  busy = true;
  langSel.disabled = true;
  document.querySelectorAll('input[name="model"]').forEach(r => { r.disabled = true; });
  fileInput.disabled = true;
  runBtn.disabled = true;
  removeBtn.disabled = true;
  show(removeNote, false);
  setError('');
  show(progressBox, true);
  screenNote();
  keepAwake();
  bar.removeAttribute('value');
  statusLine.textContent = t('Reading the file…');
  let audio;
  try {
    // Subtitle timestamps describe the decoded samples, even if the header was missing or inaccurate.
    ({ audio, seconds: duration } = await decode(file));
  } catch (e) {
    show(progressBox, false);
    setError(t('This browser cannot read the sound of this file. Try an MP3, WAV or M4A, or the desktop app.'));
    finish();
    return;
  }
  if (!audio) {
    show(progressBox, false);
    refuseLength(duration);
    finish();
    return;
  }
  statusLine.textContent = t('Preparing the speech model…');
  files.clear();
  awaitingReply = true;
  try {
    const kirinki = selectedModel === 'kirinki';
    show(stop,kirinki);
    const tiny = kirinki || selectedModel === 'tinyasr';
    if (worker && tiny) {
      worker.terminate();
      worker = null;
    }
    if (!worker) {
      const path = kirinki ? './kirinki-worker.js?v=20261230' : tiny ? './tiny-worker.js?v=20261228b' : './try-worker.js?v=20261026b';
      const current = new Worker(new URL(path, import.meta.url), { type: 'module' });
      current.tiny = tiny;
      worker = current;
      current.onmessage = (e) => { if (worker === current && awaitingReply) onMessage(e); };
      current.onerror = current.onmessageerror = (e) => { if (worker === current) workerStopped(e); };
    }
    worker.postMessage({ type: 'run', model: selectedModel, language, audio }, [audio.buffer]);
  } catch (e) {
    workerStopped(e);
  }
}

async function cacheNote() {
  removeBtn.disabled = busy || removing;
  if (model() === 'kirinki') {
    const licence = langSel.value === 'english' ? '76 MB · CC BY 4.0' : '133 MB · Apache-2.0';
    modelInfo.textContent = '\u2066Kirinki · Feanor Labs · Hugging Face · ' + licence + '\u2069. ' + t('This browser may have cached the model.');
    return;
  }
  if (model() === 'tinyasr') {
    modelInfo.textContent = '\u2066TinyASR · GitHub · 33–42 MB\u2069. ' + t('This browser may have cached the model.');
    return;
  }
  modelInfo.textContent = t('Download size for this model from Hugging Face: {size}.',
    { size: SIZES[model()] }) + ' ' + t('This browser may have cached the model.');
}

function init() {
  if (!card || typeof WebAssembly !== 'object' || !window.Worker || !window.AudioContext) {
    if (card) {
      // textContent, never innerHTML: the sentence comes from a translation catalog
      const p = document.createElement('p');
      p.className = 'try-err';
      p.textContent = t('This browser cannot run the speech model. Try a current Chrome, Edge, Firefox or Safari, '
        + 'or the free desktop app.');
      card.replaceChildren(p);
      card.hidden = false;
    }
    return;
  }
  card.hidden = false;
  if (activeLimit) activeLimit.textContent = t('Limit of {max} min per file.', { max: MAX_SECONDS / 60 });
  // Whisper in the browser does not detect the language: start from the page's language (a translated page),
  // else the browser's own.
  const base = (tag) => tag.toLowerCase().split('-')[0].replace(/^(nb|nn)$/, 'no');
  const pageLang = base(document.documentElement.lang || 'en');
  const want = pageLang !== 'en' ? pageLang : base(navigator.language || 'en');
  if (!kirinkiRadio.isConnected) {
    const label = document.createElement('label');
    kirinkiRadio.type = 'radio';
    kirinkiRadio.name = 'model';
    kirinkiRadio.value = 'kirinki';
    label.append(kirinkiRadio, ' Kirinki · Feanor Labs · 133 MB');
    tinyRadio.closest('label').before(label);
  }
  for (const button of [stop,lighter]) {
    button.type = 'button';
    button.className = 'btn';
    button.hidden = true;
    progressBox.append(button);
  }
  stop.textContent = t('Cancel');
  stop.onclick = () => {
    show(progressBox,false);
    statusLine.textContent = '';
    finish();
  };
  lighter.textContent = t('Slower than real time. Switch to TinyASR · Telegram (33–42 MB)');
  lighter.onclick = () => {
    stop.click();
    tinyRadio.checked = true;
    tinyRadio.dispatchEvent(new Event('change'));
    run();
  };
  nameLanguages();
  const known = Object.keys(languages).find((name) => base(languages[name][0]) === want);
  if (known) langSel.value = known;
  const c = navigator.connection;
  show(netWarn, Boolean(c && (c.saveData || c.type === 'cellular' || /(^|-)2g|3g/.test(c.effectiveType || ''))));
  fileInput.addEventListener('change', () => pick(fileInput.files[0]));
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault();
    drop.classList.remove('over');
    const dropped = e.dataTransfer.files;
    if (busy || !dropped.length) return;
    // A single-file picker must not keep the previous selection after a drop.
    if (dropped.length === 1) fileInput.files = dropped;
    else fileInput.value = '';
    pick(dropped[0]);
  });
  document.querySelectorAll('input[name="model"]').forEach((r) => r.addEventListener('change', () => {
    if (r === tinyRadio || r === kirinkiRadio) {
      preferred = r.value;
      try { localStorage.setItem('try-small-model', preferred); } catch { /* session only */ }
    }
    languageNote();
    cacheNote();
  }));
  langSel.addEventListener('change', () => { languageNote(); cacheNote(); });
  document.addEventListener('visibilitychange', onVisibility);
  languageNote();
  runBtn.addEventListener('click', run);
  document.querySelectorAll('[data-save]').forEach((b) => b.addEventListener('click', () => save(b.dataset.save)));
  document.querySelector('[data-copy]').addEventListener('click', async () => {
    const text = textOut.value;
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      if (resultBox.hidden || textOut.value !== text) return;
      textOut.focus();
      textOut.select();
    }
  });
  removeBtn.addEventListener('click', removeModels);
  checkLarge().then(() => { languageNote(); cacheNote(); });
  cacheNote();
}

init();
