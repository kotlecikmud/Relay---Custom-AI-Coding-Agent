"""
Pacing between calls of one API key - the "learn" mode.

One number per key: the delay (seconds) that is waited between two calls. It is stored in `rate_limit_delay_seconds`.
A switch decides whether the app learns it:

* learn OFF - the delay stays exactly as typed.
* learn ON  - the app probes for the fastest delay the key can take:
    - after every 10 calls in a row that did not trigger a rate limit the delay is lowered by 0.1 s;
    - when a rate limit happens the delay is raised by 0.5 s, learn mode switches itself OFF (the delay is now the
      *learned state*) and the caller moves on to the next key.
  Typing a value or switching learn on again simply starts a new probe from that value.

This module is pure (no database, no clock) so the rules can be unit-tested directly.
"""
from __future__ import annotations

from dataclasses import dataclass

DECREASE_EVERY = 10     # good calls in a row before the delay goes down (learn mode only)
DECREASE_STEP = 0.1     # seconds
RATE_LIMIT_STEP = 0.5   # seconds added when a rate limit is detected (learn mode only)
MIN_DELAY = 0.0
MAX_DELAY = 60.0
DEFAULT_DELAY = 2.0     # starting point of a key that has never been configured


def clamp(value: float) -> float:
    return round(max(MIN_DELAY, min(MAX_DELAY, float(value))), 3)


@dataclass
class PacerState:
    delay: float = DEFAULT_DELAY   # seconds waited between two calls
    learn: bool = True             # True = still probing, False = fixed (typed by hand or already learned)
    streak: int = 0                # good calls since the last decrease / restart


def record_success(state: PacerState) -> PacerState:
    """A call went through without triggering a limit. Only matters while learning."""
    if not state.learn:
        return state
    state.streak += 1
    if state.streak >= DECREASE_EVERY:
        state.streak = 0
        state.delay = clamp(state.delay - DECREASE_STEP)
    return state


def record_rate_limit(state: PacerState) -> PacerState:
    """The provider answered 429 / rate limited. While learning: +0.5 s and learn mode goes OFF (learned state)."""
    if not state.learn:
        return state
    state.delay = clamp(state.delay + RATE_LIMIT_STEP)
    state.learn = False
    state.streak = 0
    return state
