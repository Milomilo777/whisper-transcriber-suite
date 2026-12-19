"use strict";

const audio = document.querySelector("audio");
const lines = document.querySelectorAll(".lines button");

// A short local blob stays seekable even on hosts without byte ranges.
// Keep the native MP3 link if loading fails or playback has already begun.
async function prepareAudio() {
  try {
    const response = await fetch(audio.src);
    if (!response.ok) return;
    const clip = await response.blob();
    const url = URL.createObjectURL(clip);
    if (audio.paused && audio.currentTime === 0) {
      audio.src = url;
      audio.preload = "metadata";
    }
    return url;
  } catch {
    // The native player can retry the original URL.
  }
}

const prepared = prepareAudio();

for (const line of lines) {
  line.addEventListener("click", async () => {
    const url = await prepared;
    if (url && audio.src !== url) audio.src = url;
    audio.currentTime = Number(line.dataset.start);
    audio.play().catch(() => {
      // Playback may be interrupted by a pause or browser policy.
      audio.focus();
    });
  });
}

audio.addEventListener("timeupdate", () => {
  for (const line of lines) {
    if (audio.currentTime >= Number(line.dataset.start) && audio.currentTime < Number(line.dataset.end)) {
      line.setAttribute("aria-current", "true");
    } else {
      line.removeAttribute("aria-current");
    }
  }
});
