"""Rolling in-session conversation history with a token budget.

Long-term memory is Phase 4. Here we only keep the most recent user/assistant pairs that fit a
token budget, so the prompt (system + history + new message + reply) stays inside the LLM's
context window and prompt processing stays fast on this CPU.
"""

from __future__ import annotations

import math

from .interfaces import ChatMessage

#: Per-message overhead of chat templates (role markers etc.), in tokens.
MESSAGE_OVERHEAD = 4


def estimate_tokens(text: str) -> int:
    """Cheap, slightly pessimistic token estimate (English BPE averages ~4 chars/token).

    Good enough for budgeting; avoids a /tokenize round-trip to the server on every turn.
    """
    return math.ceil(len(text) / 3.5) + MESSAGE_OVERHEAD


class History:
    def __init__(self, token_budget: int = 1800, max_turns: int = 12):
        self.token_budget = token_budget
        self.max_turns = max_turns
        self._pairs: list[tuple[str, str]] = []

    def __len__(self) -> int:
        return len(self._pairs)

    def clear(self) -> None:
        self._pairs.clear()

    def add(self, user: str, assistant: str) -> None:
        self._pairs.append((user, assistant))
        self._trim()

    def tokens(self) -> int:
        return sum(estimate_tokens(u) + estimate_tokens(a) for u, a in self._pairs)

    def messages(self) -> list[ChatMessage]:
        out: list[ChatMessage] = []
        for user, assistant in self._pairs:
            out.append({"role": "user", "content": user})
            out.append({"role": "assistant", "content": assistant})
        return out

    def _trim(self) -> None:
        # Drop whole pairs from the front; always keep the most recent pair so a follow-up
        # question ("what did I just ask?") works even after a very long exchange.
        while len(self._pairs) > max(1, self.max_turns):
            self._pairs.pop(0)
        while len(self._pairs) > 1 and self.tokens() > self.token_budget:
            self._pairs.pop(0)
