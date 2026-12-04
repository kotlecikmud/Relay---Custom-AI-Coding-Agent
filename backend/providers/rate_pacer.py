"""
Learned pacing between calls of one API key.

Rules (all persisted per key, nothing is reset by the clock):

* The delay actually waited between two calls is the *probe*.
* After every 10 calls in a row that did not trigger a rate limit, the probe is lowered by 0.1 s (we try to go faster).
* When a rate limit happens, the probe is raised by 0.2 s. It is never raised from below the learned limit, so one
  unlucky probe cannot leave the key slower than what is known to work.
* Every call that did NOT trigger a limit records the delay it was made with. The last 200 of those values are kept
  and their median is the key's learned *limit* (`rate_limit_delay_seconds`).

This module is pure (no database, no clock) so the rules can be unit-tested directly.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

WINDOW = 200            # how many "did not trigger a limit" delays are kept
DECREASE_EVERY = 10     # good calls in a row before the probe goes down
DECREASE_STEP = 0.1     # seconds
INCREASE_STEP = 0.2     # seconds, applied on every rate limit
MIN_DELAY = 0.0
MAX_DELAY = 60.0
DEFAULT_DELAY = 2.0     # starting point of a key that has never been used


def _clamp(value: float) -> float:
    return round(max(MIN_DELAY, min(MAX_DELAY, float(value))), 3)


@dataclass
class PacerState:
    samples: List[float] = field(default_factory=list)   # last WINDOW delays that did not trigger a limit
    probe: Optional[float] = None                         # delay used for the next call (None = not learned yet)
    streak: int = 0                                       # good calls since the last decrease / rate limit
    limit: Optional[float] = None                         # median of samples (None while there are no samples)

    @classmethod
    def from_columns(cls, samples: Optional[Iterable[float]], probe: Optional[float], streak: Optional[int],
                     limit: Optional[float]) -> "PacerState":
        clean: List[float] = []
        for s in samples or []:
            try:
                clean.append(_clamp(float(s)))
            except (TypeError, ValueError):
                continue
        state = cls(samples=clean[-WINDOW:], probe=probe, streak=int(streak or 0), limit=limit)
        if state.samples:
            state.limit = median(state.samples)
        return state

    @property
    def delay(self) -> float:
        """The delay to wait before the next call."""
        if self.probe is not None:
            return _clamp(self.probe)
        if self.limit is not None:
            return _clamp(self.limit)
        return DEFAULT_DELAY


def median(values: List[float]) -> float:
    return _clamp(statistics.median(values))


def record_success(state: PacerState, delay_used: Optional[float] = None) -> PacerState:
    """A call went through without triggering a limit."""
    used = _clamp(state.delay if delay_used is None else delay_used)
    state.samples.append(used)
    del state.samples[:-WINDOW]
    state.limit = median(state.samples)
    state.streak += 1
    if state.probe is None:
        state.probe = state.limit
    if state.streak >= DECREASE_EVERY:
        state.streak = 0
        state.probe = _clamp(state.probe - DECREASE_STEP)
    return state


def record_rate_limit(state: PacerState) -> PacerState:
    """The provider answered 429 / rate limited."""
    base = state.delay
    if state.limit is not None:
        base = max(base, state.limit)
    state.probe = _clamp(base + INCREASE_STEP)
    state.streak = 0
    return state
