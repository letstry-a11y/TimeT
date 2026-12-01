export type ChangeTopic = "time" | "goals" | "knowledge" | "conversation" | "reviews";
export type Snapshot = { generation: string; versions: Record<ChangeTopic, number> };
export type Subscription = { topics: readonly ChangeTopic[]; changed: () => void };
const intervalMs = 15_000;

// One foreground request serves all subscribed views in this tab. A new login
// gets a fresh baseline and cannot receive the old account's late responses.
export class AccountMonitor {
  constructor(private readonly read: (signal: AbortSignal) => Promise<Snapshot>) {}

  private listeners = new Set<Subscription>();
  private last?: Snapshot;
  private timer?: number;
  private request?: AbortController;
  private failures = 0;

  add(listener: Subscription) {
    this.listeners.add(listener);
    if (this.listeners.size === 1) {
      window.addEventListener("focus", this.wake);
      window.addEventListener("online", this.wake);
      window.addEventListener("offline", this.wake);
      document.addEventListener("visibilitychange", this.wake);
      this.wake();
    }
  }

  remove(listener: Subscription) {
    this.listeners.delete(listener);
    if (this.listeners.size) return false;
    this.request?.abort();
    this.clearTimer();
    window.removeEventListener("focus", this.wake);
    window.removeEventListener("online", this.wake);
    window.removeEventListener("offline", this.wake);
    document.removeEventListener("visibilitychange", this.wake);
    return true;
  }

  private clearTimer() {
    window.clearTimeout(this.timer);
    this.timer = undefined;
  }

  private visible() {
    return this.listeners.size > 0 && !document.hidden && navigator.onLine !== false;
  }

  private wake = () => {
    this.clearTimer();
    if (this.visible() && !this.request) void this.check();
  };

  private async check() {
    const controller = new AbortController();
    this.request = controller;
    try {
      const data = await this.read(controller.signal);
      if (controller.signal.aborted || !this.visible()) return;
      const previous = this.last;
      this.last = data;
      this.failures = 0;
      if (previous) {
        this.listeners.forEach((listener) => {
          if (previous.generation !== data.generation ||
              listener.topics.some((topic) => previous.versions[topic] !== data.versions[topic])) {
            listener.changed();
          }
        });
      }
    } catch {
      this.failures = Math.min(4, this.failures + 1);
    } finally {
      this.request = undefined;
      if (this.visible()) {
        const delay = Math.min(120_000, intervalMs * 2 ** this.failures);
        this.timer = window.setTimeout(this.wake, delay);
      }
    }
  }
}
