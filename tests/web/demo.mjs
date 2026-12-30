// Node 22+ with --experimental-vm-modules. Load the browser modules unchanged.
// Each page gets its own globals. Nothing fetches a library or starts an ASR worker.
import { readFileSync } from 'node:fs';
import { createContext, SourceTextModule } from 'node:vm';

export async function loadSite(path, globals = {}) {
  const context = createContext(globals);
  function read(url) {
    return new SourceTextModule(readFileSync(url, 'utf8'), {
      context, identifier: url.href,
      initializeImportMeta(meta) { meta.url = url.href; },
    });
  }
  const entry = read(new URL('../../site/' + path, import.meta.url));
  await entry.link((spec, parent) => read(new URL(spec, parent.identifier)));
  await entry.evaluate();
  return entry.namespace;
}

export function control(value = '') {
  const events = new Map();
  return {
    value, textContent: '', hidden: false, disabled: false,
    classList: { add() {}, remove() {} },
    append() {}, before() {}, replaceChildren() {}, dispatchEvent() {},
    closest() { return control(); },
    hasAttribute() { return false; },
    removeAttribute(name) { delete this[name]; },
    addEventListener(name, callback) { events.set(name, callback); },
    emit(name, event = {}) { return events.get(name)(event); },
    click() { if (!this.disabled) return this.emit('click'); },
  };
}

export function recording(name, seconds, sample, decodedSeconds = seconds) {
  return {
    name, type: 'audio/wav', seconds,
    async arrayBuffer() {
      const pcm = new Float32Array(16000 * decodedSeconds);
      pcm[0] = sample;
      return pcm.buffer;
    },
  };
}

export async function demo({
  requestAdapter = async () => ({}),
  cache = { keys: async () => [] }, wakeLock, workerFailure, clipboard,
  language = 'en', strings = {}, staticNote = language === 'en',
} = {}) {
  const fields = new Map();
  function get(key) {
    if (!fields.has(key)) fields.set(key, control());
    return fields.get(key);
  }
  const field = name => get('[data-' + name + ']');
  field('model-info').hasAttribute = name => name === 'data-model-info-static' && staticNote;
  const small = control('small'), large = control('large');
  small.checked = true;
  const saves = ['txt', 'srt', 'vtt'].map(save => ({ ...control(), dataset: { save } }));
  const downloads = [], media = [], workers = [];
  class Worker {
    constructor() {
      if (workerFailure === 'constructor') throw new Error('No worker available');
      workers.push(this);
    }
    postMessage(message) {
      if (workerFailure === 'postMessage') throw new Error('Transfer failed');
      this.command = message;
    }
    terminate() { this.terminated = true; }
    send(data) { this.onmessage({ data }); }
  }
  class AudioContext {
    async decodeAudioData(buffer) {
      const samples = new Float32Array(buffer);
      return {
        length: samples.length, duration: samples.length / 16000, numberOfChannels: 1,
        getChannelData: () => samples,
      };
    }
    async close() {}
  }
  class PageURL extends URL {
    static createObjectURL(object) { return object; }
    static revokeObjectURL() {}
  }
  const document = {
    ...control(), documentElement: { lang: language }, body: { appendChild() {} },
    getElementById: () => ({ textContent: JSON.stringify(strings) }),
    querySelector(selector) {
      if (selector.endsWith(':checked')) return large.checked ? large : small;
      if (selector.includes('[value="large"]')) return large;
      if (selector.includes('[value="small"]')) return small;
      return get(selector);
    },
    querySelectorAll: selector => selector === '[data-save]' ? saves : [small, large],
    createElement(tag) {
      if (tag === 'a') return {
        click() { downloads.push({ name: this.download, blob: this.href }); }, remove() {},
      };
      const element = control();
      media.push(element);
      return element;
    },
  };
  const navigator = { language: 'en', gpu: { requestAdapter } };
  if (wakeLock) navigator.wakeLock = wakeLock;
  if (clipboard) navigator.clipboard = clipboard;
  const window = { Worker, AudioContext, matchMedia: () => ({ matches: false }) };
  await loadSite('try/try.js', {
    document, navigator, window, Worker, AudioContext, URL: PageURL, Blob,
    caches: { open: async () => cache },
    setTimeout() {}, setInterval() {}, clearInterval() {},
  });
  function choose(file, viaDrop = false) {
    const index = media.length;
    const input = field('file');
    if (viaDrop) {
      field('drop').emit('drop', { preventDefault() {}, dataTransfer: { files: [file] } });
    } else if (!input.disabled) {
      input.files = [file];
      input.emit('change');
    }
    return async () => {
      const element = media[index];
      if (!element) return; // A busy page may legitimately decline the new file.
      element.duration = file.seconds;
      element.onloadedmetadata();
      await Promise.resolve();
    };
  }
  return { field, choose, small, large, saves, downloads, workers };
}
