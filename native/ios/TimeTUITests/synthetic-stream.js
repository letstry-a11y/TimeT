// Installed only by the loopback TLS test fixture for an explicitly marked page.
Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
  configurable: true,
  value: async () => {
    const context = new AudioContext();
    const running = context.resume();
    const stream = context.createMediaStreamDestination();
    const player = context.createBufferSource();
    try {
      const response = await fetch("/fixture-audio/wave", { cache: "no-store" });
      if (!response.ok) throw new Error("Missing synthetic audio fixture");
      player.buffer = await context.decodeAudioData(await response.arrayBuffer());
      player.connect(stream);
      await running;
      // Let the production recorder finish loading and connect its worklet.
      player.start(context.currentTime + 1);
      const release = () => {
        player.disconnect();
        void context.close().catch(() => {});
      };
      player.addEventListener("ended", release, { once: true });
      window.addEventListener("pagehide", release, { once: true });
      return stream.stream;
    } catch (error) {
      player.disconnect();
      await context.close().catch(() => {});
      throw error;
    }
  },
});
