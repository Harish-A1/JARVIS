// Collapsible chat / transcript log. Keeps the DOM bounded so a long session
// does not grow WebView memory without limit.

const MAX_ENTRIES = 200;

export type Role = "user" | "assistant" | "system" | "error";

export class Transcript {
  private streaming: HTMLElement | null = null;

  constructor(
    private readonly log: HTMLElement,
    private readonly partialEl: HTMLElement,
  ) {}

  add(role: Role, text: string): HTMLElement {
    const el = document.createElement("div");
    el.className = `msg ${role}`;
    el.textContent = text;
    this.log.appendChild(el);
    while (this.log.childElementCount > MAX_ENTRIES) this.log.firstElementChild?.remove();
    this.scroll();
    return el;
  }

  /** Live (non-final) speech transcript, shown under the orb. */
  partial(text: string) {
    this.partialEl.textContent = text;
    this.partialEl.classList.toggle("visible", text.length > 0);
  }

  final(text: string) {
    this.partial("");
    if (text.trim()) this.add("user", text);
  }

  assistantDelta(text: string) {
    if (!this.streaming) {
      this.streaming = this.add("assistant", "");
      this.streaming.classList.add("streaming");
    }
    this.streaming.textContent += text;
    this.scroll();
  }

  assistantDone(text: string) {
    if (this.streaming) {
      // Trust the final text from the core over our concatenation.
      if (text) this.streaming.textContent = text;
      this.streaming.classList.remove("streaming");
      this.streaming = null;
    } else if (text) {
      this.add("assistant", text);
    }
  }

  /** Abandon an in-flight assistant message (cancel / error). */
  interrupt() {
    if (this.streaming) {
      this.streaming.classList.remove("streaming");
      this.streaming.classList.add("interrupted");
      this.streaming = null;
    }
    this.partial("");
  }

  private scroll() {
    this.log.scrollTop = this.log.scrollHeight;
  }
}
