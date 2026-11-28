"""Wall-clock and cumulative token limits for a resumable investigation."""

from __future__ import annotations

import time
from dataclasses import dataclass

from .config import RunConfig


class BudgetExceeded(RuntimeError):
    """A run reached its configured resource limit."""


@dataclass(slots=True)
class RunBudget:
    config: RunConfig
    started_at: float
    tokens_used: int = 0

    def check(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        if current - self.started_at >= self.config.max_seconds:
            raise BudgetExceeded("run time limit exceeded")
        if self.tokens_used >= self.config.max_tokens:
            raise BudgetExceeded("run token limit exceeded")

    def consume_tokens(self, count: int, *, now: float | None = None) -> None:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("token count must be nonnegative")
        self.check(now=now)
        if self.tokens_used + count > self.config.max_tokens:
            raise BudgetExceeded("run token limit exceeded")
        self.tokens_used += count
