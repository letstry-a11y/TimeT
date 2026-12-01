// Keep raw samples in the current tab until its owner explicitly requests transcription.
class JournalRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.chunk = new Float32Array(2048);
    this.used = 0;
    this.recording = true;
    this.port.onmessage = ({ data }) => {
      if (data !== 'finish') return;
      this.recording = false;
      if (this.used) this.port.postMessage(this.chunk.slice(0, this.used));
      this.port.postMessage('finished');
    };
  }
  process(inputs) {
    if (!this.recording) return false;
    const samples = inputs[0]?.[0];
    if (samples) {
      for (let offset = 0; offset < samples.length;) {
        const n = Math.min(samples.length - offset, this.chunk.length - this.used);
        this.chunk.set(samples.subarray(offset, offset + n), this.used);
        this.used += n;
        offset += n;
        if (this.used === this.chunk.length) {
          this.port.postMessage(this.chunk, [this.chunk.buffer]);
          this.chunk = new Float32Array(2048);
          this.used = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('journal-recorder', JournalRecorder);
