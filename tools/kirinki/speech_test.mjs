import { speech } from "../../core/backends/kirinki/speech.mjs";
function check(ok) {
  if (!ok) throw Error("unexpected result");
}
Deno.test("silence, split phrases, last tail, and chunk independence", () => {
  const audio = new Float32Array(16000 * 22);
  audio.fill(.1, 3200, 16000 * 8);
  audio.fill(-.1, 16000 * 9, 16000 * 21);
  for (const size of [80000, 16000 * 22]) {
    const stream = speech(() => "می‌روم");
    const cues = [];
    for (let i = 0; i < audio.length; i += size) {
      cues.push(...stream(audio.subarray(i, i + size), false));
    }
    cues.push(...stream(new Float32Array(), true));
    check(cues.length === 2 && cues[0].start === .2 && cues[0].end === 8);
    check(
      cues[1].start === 9 && cues[1].end === 21 && cues[1].text === "می‌روم",
    );
  }
  check(!speech(() => "invented")(new Float32Array(32000), true).length);
});

Deno.test("quiet French speech survives, digital silence stays empty", () => {
  const audio = new Float32Array(16000).fill(.0005);
  check(speech(() => "à Paris")(audio, true)[0]?.text === "à Paris");
  check(!speech(() => "Paris")(audio.fill(0), true).length);
});
Deno.test("a loud next block cannot erase pending quiet speech", () => {
  const push = speech(() => "声");
  const a = new Float32Array(80000).fill(.0005, 16000, 74300);
  const b = new Float32Array(80000).fill(.3, 16000, 106000 - 80000);
  const cues = [...push(a, false), ...push(b, true)];
  check(cues.length === 2 && cues[0].start === 1 && cues[1].start === 6);
});
Deno.test("forced cut keeps a whole crossing word and emits its overlap once", () => {
  const audio = new Float32Array(16000 * 34).fill(.1);
  audio.fill(-.1, 315200, 324800);
  for (
    const [left, right, want] of [
      ["we say hello there", "Hello there again", "we say hello there again"],
      [
        "東京都の桜がとても美しいですね",
        "都の桜がとても美しいですね、また来年。",
        "東京都の桜がとても美しいですね また来年。",
      ],
      ["今日は東京", "東京です", "今日は東京 です"],
    ]
  ) {
    let calls = 0;
    const push = speech((pcm) => {
      check(pcm.filter((n) => n < 0).length === 9600);
      return ++calls === 1 ? left : right;
    });
    const cues = [];
    for (let i = 0; i < audio.length; i += 80000) {
      cues.push(
        ...push(audio.subarray(i, i + 80000), i + 80000 >= audio.length),
      );
    }
    check(cues.map((c) => c.text).join(" ") === want);
    check(cues.length === 2 && cues[0].end === cues[1].start);
  }
});
Deno.test("restart restores both sides of a crossing word", () => {
  const prior = {
    audio: new Float32Array(32000).fill(.1),
    text: "today in Tokyo",
  };
  const push = speech((pcm) => {
    check(pcm.length === 80000);
    return "in Tokyo tonight";
  }, prior);
  const cues = push(new Float32Array(48000).fill(.1), true);
  check(cues.length === 1 && cues[0].text === "tonight" && cues[0].start === 0);
});
