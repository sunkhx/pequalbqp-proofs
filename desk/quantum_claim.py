"""Instantiate a base-catalogue Nat predicate using a single proof-header claim."""

import re

TYPED = {"value", "search"}
NAT = r"(?:0|[1-9][0-9]{0,3})"
HEADER = "-- PBQP "


def shard(unit):
    bounds = unit.get("search_range")
    if (not isinstance(bounds, list) or len(bounds) != 2
            or not all(type(n) is int for n in bounds)
            or not 0 <= bounds[0] < bounds[1] <= 10000
            or not unit["statement"].startswith(f"fun i : ℕ => {bounds[0]} ≤ i ∧ i < {bounds[1]} ∧ ")):
        raise ValueError("invalid search range or mismatch with frozen statement")
    return bounds


def goal(unit, claim):
    """Only canonical ASCII numerals may enter Lean source from a claim."""
    predicate = unit['statement']
    if unit['kind'] == 'search':
        lo, hi = shard(unit)
        if claim == 'exhausted':
            return f'∀ i : ℕ, ¬ (({predicate}) i)'
        operation = 'found'
    elif unit['kind'] == 'value':
        operation = 'value'
    else:
        raise ValueError('this unit does not take a value or search claim')
    match = re.fullmatch(operation + ' (' + NAT + ')', claim)
    if not match:
        raise ValueError(f'expected {operation} and a canonical decimal integer from 0 to 9999')
    if operation == 'found' and not lo <= int(match[1]) < hi:
        raise ValueError(f'code outside assigned range [{lo},{hi})')
    return f'({predicate}) {match[1]}'


def proof_goal(unit, data):
    if unit['kind'] not in TYPED:
        return unit['statement']
    lines = data.splitlines()
    prefix = HEADER.encode('ascii')
    if not lines or not lines[0].startswith(prefix) or any(line.lstrip(b' \t').startswith(prefix) for line in lines[1:]):
        raise ValueError('expected exactly one -- PBQP claim, on the first line')
    try:
        claim = lines[0][len(prefix):].decode('ascii')
    except UnicodeDecodeError:
        raise ValueError('claim must use ASCII') from None
    return goal(unit, claim)
