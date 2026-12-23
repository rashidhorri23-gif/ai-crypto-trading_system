"""System 1 event-driven paper engine. No exchange order API.
Caller supplies ordered prices, daily channels and ATR, and portfolio group limits.
"""
from dataclasses import dataclass, field

@dataclass
class Unit:
    entry: float
    stop: float
    qty: float
    entry_fee: float = 0.0

@dataclass
class Position:
    side: int
    n: float
    units: list = field(default_factory=list)

def unit_quantity(equity, n):
    if equity <= 0 or n <= 0:
        raise ValueError("Positive equity and N required")
    return equity * 0.01 / n

def entry_allowed(previous_outcome, failsafe=False):
    if previous_outcome not in ("WIN", "LOSS", "UNKNOWN"):
        raise ValueError("Invalid previous outcome")
    return failsafe or previous_outcome == "LOSS"

def can_add(side, symbol, positions, close_group, loose_group):
    # Groups are supplied explicitly; unknown groups must not be silently ignored.
    if symbol not in close_group or symbol not in loose_group:
        return False
    count = lambda p: len(p.units)
    if symbol in positions and positions[symbol].side != side:
        return False
    if sum(count(p) for p in positions.values() if p.side == side) >= 12:
        return False
    if symbol in positions and count(positions[symbol]) >= 4:
        return False
    for groups, limit in ((close_group, 6), (loose_group, 10)):
        group = groups[symbol]
        used = sum(count(p) for s, p in positions.items()
                   if p.side == side and groups.get(s) == group)
        if used >= limit:
            return False
    return True

def add_unit(position, fill, equity):
    if len(position.units) >= 4:
        raise ValueError("Four-unit maximum")
    if position.units:
        last = position.units[-1].entry
        if position.side * (fill - last) < 0.5 * position.n - 1e-10:
            raise ValueError("Add requires 0.5N from previous fill")
        for unit in position.units:
            unit.stop += position.side * 0.5 * position.n
    position.units.append(Unit(fill, fill - position.side * 2 * position.n,
                               unit_quantity(equity, position.n)))

def exit_reason(position, price, exit_low, exit_high):
    if not position.units:
        return None
    if any(position.side * (price - u.stop) <= 0 for u in position.units):
        return "STOP"
    if position.side == 1 and price < exit_low:
        return "CHANNEL_10"
    if position.side == -1 and price > exit_high:
        return "CHANNEL_10"
    return None

def shadow_outcome(side, entry, n, price, exit_low, exit_high):
    if side * (price - entry) <= -2 * n:
        return "LOSS"
    channel_exit = price < exit_low if side == 1 else price > exit_high
    if channel_exit:
        return "WIN" if side * (price - entry) > 0 else "LOSS"
    return None
