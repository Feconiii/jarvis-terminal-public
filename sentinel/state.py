"""Sentinel state machine — anti-whipsaw by construction (ARCHITECTURE.md §5).
Escalation: needs the target level above current for PERSIST consecutive readings AND ≥3
sub-signals elevated. De-escalation: needs COOLDOWN consecutive calmer readings, steps down
through RECOVERY_WATCH → RECOVERY_CONFIRMED before NORMAL (never V-bottom straight to calm)."""
from __future__ import annotations

LEVELS = ["NORMAL", "WATCH", "FRAGILE", "DEFENSIVE", "HIGH_RISK"]
ELEVATED_SUBS = 3    # independent sub-signals >= 60 required for FRAGILE and above


def target_level(reading: dict) -> int:
    """Map composites to the level the tape is arguing for right now."""
    scores = [s for s in (reading.get("tactical"), reading.get("fragility")) if s is not None]
    if not scores:
        return 0
    worst = max(scores)
    if worst >= 75:
        return 4
    if worst >= 65:
        return 3
    if worst >= 55:
        return 2
    if worst >= 45:
        return 1
    return 0


class StateMachine:
    """persist/cooldown are in READINGS: live = 10-min cycles (2 ≈ 20 min), daily replay
    passes persist=1 so a full elevated day counts — a day IS ≥2 live cycles."""

    def __init__(self, state: str = "NORMAL", persist: int = 2, cooldown: int = 3):
        self.level = LEVELS.index(state) if state in LEVELS else 0
        self.persist, self.cooldown = persist, cooldown
        self.recovery = None            # None | "WATCH" | "CONFIRMED"
        self._up = self._down = self._refail = 0

    @property
    def state(self) -> str:
        if self.recovery == "WATCH":
            return "RECOVERY_WATCH"
        if self.recovery == "CONFIRMED":
            return "RECOVERY_CONFIRMED"
        return LEVELS[self.level]

    def step(self, reading: dict) -> dict | None:
        """Feed one reading; returns a transition dict when the state changes, else None."""
        tgt = target_level(reading)
        elevated = sum(1 for s in reading.get("subs", {}).values() if s["score"] >= 60)
        prev = self.state

        # FAILED BOUNCE — the 2026-07-25 fix. If we're watching for recovery and danger
        # RE-ASSERTS at or above the level we were sitting at, the bounce is failing: cancel the
        # recovery and snap back to danger (fires a fresh alert). Before this, tgt==level while in
        # RECOVERY_WATCH fell through to the no-op `else` and the machine sat in a reassuring
        # state for days while the book bled -6.6% (Fri -4.9%). Recovery must be revocable.
        if self.recovery is not None and tgt >= self.level:
            self._refail += 1
            self._up = self._down = 0
            if self._refail >= self.persist:
                self.recovery = None
                if tgt > self.level:
                    self.level = min(len(LEVELS) - 1, self.level + 1)
                self._refail = 0
            if self.state != prev:
                return self._transition(prev, tgt, elevated, reading)
            # fall through only if not yet confirmed — keep counting
            if self.recovery is not None:
                return None
        else:
            self._refail = 0

        if tgt > self.level:
            self._up += 1
            self._down = 0
            gated = tgt >= 2 and elevated < ELEVATED_SUBS
            if self._up >= self.persist and not gated:
                # violent tape (target 2+ levels above, 4+ signals screaming) may jump 2 —
                # a crash that develops in hours must not take half a week of ladder steps
                jump = 2 if (tgt - self.level >= 2 and elevated >= 4) else 1
                self.level = min(len(LEVELS) - 1, self.level + jump)
                self.recovery = None
                self._up = 0
        elif tgt < self.level:
            self._down += 1
            self._up = 0
            if self._down >= self.cooldown:
                self._down = 0
                if self.level >= 2 and self.recovery is None:
                    self.recovery = "WATCH"          # don't chase the first bounce
                elif self.recovery == "WATCH":
                    # CONFIRMED demands positive healing evidence (≥3 of: breadth healed,
                    # semis breadth/RS back, SPY trend up, up-volume dominant, dist days
                    # cleared) — cooling alone re-arms WATCH; this is the July-9 headfake fix
                    if reading.get("healing", 0) >= 3:
                        self.recovery = "CONFIRMED"
                elif self.recovery == "CONFIRMED":
                    # recovery proven calm → settle directly at what the tape argues for,
                    # never re-labeling the climb-down as fresh danger (Dec-05 replay bug)
                    self.recovery = None
                    self.level = tgt
                else:
                    self.level -= 1
        else:
            self._up = self._down = 0

        if self.state != prev:
            return self._transition(prev, tgt, elevated, reading)
        return None

    def _transition(self, prev, tgt, elevated, reading):
        return {"date": reading.get("date"), "prev": prev, "new": self.state,
                "target": LEVELS[tgt], "elevated_subs": elevated,
                "tactical": reading.get("tactical"), "fragility": reading.get("fragility"),
                "evidence": {k: v["detail"] for k, v in
                             sorted(reading.get("subs", {}).items(),
                                    key=lambda kv: -kv[1]["score"])[:4]}}
