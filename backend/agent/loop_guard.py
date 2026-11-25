"""
Stops the agent from spinning in circles.

The agent loop already blocks a few specific runaway patterns (identical searches, failing edits to one file). What it did not
have is a *general* answer to "several steps in a row and nothing new happened". Typical ways a model gets there:

* it re-reads or re-searches the same thing because the earlier output was trimmed from its context window,
* it re-runs a command that was blocked as a duplicate, with the arguments slightly reformatted,
* it writes the same file content again and again,
* it alternates between two or three calls (A, B, A, B, ...).

`LoopGuard` looks at each *round* (one model reply and the tool calls it made) and decides whether that round made progress.
Consecutive rounds without progress escalate:

    stalled >= WARN_AT      -> "warn":   tell the model it is repeating itself and must change approach or finish
    stalled >= DISABLE_AT   -> "disable": take every tool away for one reply, so the model has to answer in text and the task
                                          ends with an honest summary of what is done and what blocks it
    tools were disabled and the model still asked for tools -> "stop": fail the task with a clear message

Progress is deliberately generous so that real work is never interrupted: a successful change, or a read-only call that has
not been made before (new information), resets the counter.
"""
from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional

WARN_AT = 2          # consecutive stalled rounds before the model is warned
DISABLE_AT = 4       # ... before tools are taken away for one reply
RECENT_MUTATIONS = 3 # an identical write/edit within this many mutations is a repeat, not progress
CYCLE_WINDOW = 10    # rounds remembered for cycle detection
CYCLE_REPEATS = 3    # the same round signature this many times inside the window counts as a cycle


def call_signature(name: str, arguments: Optional[Dict[str, Any]]) -> str:
    raw = json.dumps(arguments or {}, sort_keys=True, default=str)
    return f"{name}:{hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]}"


@dataclass
class CallOutcome:
    """What one tool call did, as far as progress is concerned."""
    name: str
    signature: str
    ok: bool = True            # the call ran without an error
    mutating: bool = False     # it changes the workspace (write / edit / delete / commit ...)
    duplicate: bool = False    # blocked or answered from cache because the same call was already made
    noop: bool = False         # an edit that changed nothing


@dataclass
class GuardVerdict:
    action: str = "ok"         # ok | warn | disable | stop
    stalled: int = 0
    reason: str = ""
    message: str = ""          # text for the model (warn / disable) or the user (stop)


WARN_NOTE = (
    "[Loop warning] The last {n} steps produced nothing new: {reason}. Do NOT repeat those calls. Either use what you already "
    "have to make the change now, try a genuinely different approach (a different file, query or command), or finish by replying "
    "with a short summary of what is done and what is blocking you."
)
DISABLE_NOTE = (
    "[Loop stop] You kept repeating the same steps ({reason}), so tools are switched off for your next reply. Reply in plain text "
    "only: say what has been done, what is still missing, and what exactly is blocking you. Do not call any tool."
)


@dataclass
class LoopGuard:
    stalled: int = 0
    tools_disabled: bool = False
    _seen_reads: set = field(default_factory=set)
    _seen_failures: set = field(default_factory=set)
    _recent_mutations: Deque[str] = field(default_factory=lambda: deque(maxlen=RECENT_MUTATIONS))
    _recent_rounds: Deque[str] = field(default_factory=lambda: deque(maxlen=CYCLE_WINDOW))
    _last_reason: str = ""

    # ---- bookkeeping -------------------------------------------------------------------------
    def forget_reads(self) -> None:
        """The workspace changed, so an earlier read-only call may now return something different."""
        self._seen_reads.clear()

    def _judge(self, c: CallOutcome) -> str:
        """'progress' | 'stall' | 'neutral' for one call.

        A failure with arguments not tried before is neutral (the model is still exploring, e.g. probing paths); the same failing
        call again is a stall. A no-op edit is neutral here because the edit-loop guard in the agent loop already owns that case.
        """
        if c.duplicate:
            return "stall"
        if c.noop:
            return "neutral"
        if not c.ok:
            if c.signature in self._seen_failures:
                return "stall"
            self._seen_failures.add(c.signature)
            return "neutral"
        if c.mutating:
            if c.signature in self._recent_mutations:
                return "stall"
            self._recent_mutations.append(c.signature)
            return "progress"
        if c.signature in self._seen_reads:
            return "stall"
        self._seen_reads.add(c.signature)
        return "progress"

    @staticmethod
    def _explain(calls: List[CallOutcome]) -> str:
        if any(c.duplicate for c in calls):
            return "the same call was made again"
        if any(c.noop for c in calls):
            return "an edit changed nothing"
        if any(not c.ok for c in calls):
            return "the calls kept failing"
        return "the same calls keep coming back"

    # ---- the per-round decision ----------------------------------------------------------------
    def end_round(self, calls: List[CallOutcome]) -> GuardVerdict:
        """Call once after all tool calls of a model reply have run."""
        if not calls:
            return GuardVerdict(action="ok", stalled=self.stalled)

        judged = [self._judge(c) for c in calls]         # every call must update the seen-sets, so no short-circuit
        progressed = "progress" in judged

        round_sig = "|".join(sorted(c.signature for c in calls))
        self._recent_rounds.append(round_sig)
        cycling = sum(1 for r in self._recent_rounds if r == round_sig) >= CYCLE_REPEATS
        if cycling and progressed and not any(c.mutating and c.ok and not c.duplicate and not c.noop for c in calls):
            progressed = False                           # only "new" because a set was cleared; the loop is the same

        if progressed:
            self.stalled = 0
            self._last_reason = ""
            return GuardVerdict(action="ok", stalled=0)
        if "stall" not in judged and not cycling:
            return GuardVerdict(action="ok", stalled=self.stalled)    # only new failures / no-op edits: neither progress nor a loop

        self.stalled += 1
        self._last_reason = "the same sequence of calls is being repeated" if cycling else self._explain(calls)
        return self._verdict()

    def _verdict(self) -> GuardVerdict:
        if self.stalled >= DISABLE_AT:
            self.tools_disabled = True
            return GuardVerdict("disable", self.stalled, self._last_reason, DISABLE_NOTE.format(reason=self._last_reason))
        if self.stalled >= WARN_AT:
            return GuardVerdict("warn", self.stalled, self._last_reason,
                                WARN_NOTE.format(n=self.stalled, reason=self._last_reason))
        return GuardVerdict("ok", self.stalled, self._last_reason)

    def on_reply_without_tools(self) -> None:
        """The model answered in text. If tools were switched off that is exactly the exit we wanted."""
        self.tools_disabled = False
        self.stalled = 0

    def stop_message(self) -> str:
        return (
            "Agent stopped: it kept repeating the same steps without making progress "
            f"({self._last_reason or 'no new information'}), even after being told to change approach. "
            "Send a narrower instruction (name the file or function to change), or switch to a different model, and try again."
        )
