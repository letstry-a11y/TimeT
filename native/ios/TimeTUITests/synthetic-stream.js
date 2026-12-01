// The production recorder resumes its AudioContext in the tap gesture. Feed
// synthetic audio into that same real WebKit context without opening a microphone.
let recordingContext;
let stage = "Armed";
function report(value) {
  stage += " → " + value;
  const label = document.querySelector("#fixture-audio-stage");
  if (label) label.textContent = stage;
}
const resumeAudio = AudioContext.prototype.resume;
AudioContext.prototype.resume = function (...args) {
  recordingContext = this;
  const result = resumeAudio.apply(this, args);
  result.then(() => report("WebKit audio context running"), () => report("Audio context could not resume"));
  return result;
};
// Install on the WebIDL prototype. WebKit can release an unretained instance
// wrapper between navigation and the first tap.
Object.defineProperty(MediaDevices.prototype, "getUserMedia", {
  configurable: true,
  value: async () => {
    const context = recordingContext;
    if (!context) throw new Error("No production audio context");
    report("Preparing synthetic stream");
    const response = await fetch("/fixture-audio/wave", { cache: "no-store" });
    if (!response.ok) throw new Error("Missing synthetic audio fixture");
    const buffer = await context.decodeAudioData(await response.arrayBuffer());
    const stream = context.createMediaStreamDestination();
    const player = context.createBufferSource();
    player.buffer = buffer;
    player.connect(stream);
    player.start(context.currentTime + 1);
    player.addEventListener("ended", () => player.disconnect(), { once: true });
    report("Synthetic stream delivered · " + context.state);
    return stream.stream;
  },
});
window.addEventListener("load", () => {
  const marker = document.createElement("div");
  marker.style.cssText = "position:fixed;top:0;right:0;z-index:9999;font:10px sans-serif;pointer-events:none;background:#fff;color:#444;max-width:210px";
  const label = document.createElement("span");
  label.textContent = "Synthetic audio input";
  const progress = document.createElement("span");
  progress.id = "fixture-audio-stage";
  progress.textContent = stage;
  marker.append(label, document.createElement("br"), progress);
  document.body.appendChild(marker);
}, { once: true });
