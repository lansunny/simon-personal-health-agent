"""Phase 0.5. Offline stopping decisions, in five-minute ticks."""
from dataclasses import dataclass
from itertools import product
from math import prod
from random import Random

PRIMARY, BACKUP, BOTH = 1, 2, 3
H = 9
MISS = 40.
METHODS = ("now", "deadline", "early10", "first_loss", "independent", "fixed_fit", "bellman", "guarded")


@dataclass(frozen=True)
class Receipt:
    revision: int
    through: int  # inclusive
    accepted: bool
    main_domains: frozenset[str]
    spare_domains: frozenset[str]

    def active(self, revision, due):
        return self.accepted and self.revision == revision and self.through >= due

    def separated(self, revision, due):
        return bool(self.active(revision, due) and self.main_domains and self.spare_domains
                    and self.main_domains.isdisjoint(self.spare_domains))


def receipt(profile, due, revision=1):
    main = frozenset(("powerA", "netA"))
    spare = frozenset(("powerB", "netB"))
    if profile == "shared":
        spare = frozenset(("powerA", "netB"))
    if profile == "unknown":
        spare = frozenset()
    if profile not in ("isolated", "shared", "unknown", "stale", "short", "refused"):
        raise ValueError(profile)
    return Receipt(revision-int(profile=="stale"), due-int(profile=="short"),
                   profile!="refused", main, spare)


@dataclass(frozen=True)
class Rates:
    verified: tuple
    main: tuple
    spare: tuple
    common: tuple

    def __post_init__(self):
        if any(len(seq) != H or any(not 0 <= x <= 1 for x in seq)
               for seq in (self.verified, self.main, self.spare, self.common)):
            raise ValueError("invalid hazard table")


BASE = Rates((.20,.16,.12,.09,.06,.05,.04,.03,.02),
             (.003,.005,.008,.012,.018,.022,.024,.026,.030),
             (.004,.004,.005,.006,.007,.009,.010,.012,.014),
             (.002,.003,.005,.008,.010,.012,.014,.016,.018))
ZERO = (0.,)*H


def lifetime(rates, rng):
    return next((i for i, p in enumerate(rates, 1) if rng.random() < p), H+1)


def km(observations):
    """(last observed tick, event at that tick). Censor after the tick."""
    if any(not 1 <= t <= H for t, _ in observations):
        raise ValueError("invalid observation time")
    rows, survival = [], 1.
    for t in range(1, H+1):
        risk = sum(u >= t for u, _ in observations)
        if not risk:
            raise ValueError("unobserved tail")
        events = sum(u == t and hit for u, hit in observations)
        censored = sum(u == t and not hit for u, hit in observations)
        hazard = events / risk
        survival *= 1-hazard
        rows.append(dict(t=t, risk=risk, events=events, censored=censored,
                         hazard=hazard, survival=survival))
    return rows


def learn(n=12000, seed=5100):
    rng = Random(seed)
    samples, tables = [], []
    for name in ("verified", "main", "spare", "common"):
        obs = []
        for _ in range(n):
            event = lifetime(getattr(BASE, name), rng)
            end = rng.randint(1, H-1) if rng.random() < .4 else H
            obs.append((min(end,event), event <= end))
        rows = km(obs)
        samples.extend(dict(component=name, **r) for r in rows)
        tables.append(tuple(r["hazard"] for r in rows))
    return Rates(*tables), samples


def transition(mask, a, b, c, assume_independent=False):
    if assume_independent:
        # Preserve marginal failure probabilities, remove joint dependency.
        a, b, c = 1-(1-a)*(1-c), 1-(1-b)*(1-c), 0.
    row = [c, 0., 0., 0.]
    for first, second in product((0, 1), repeat=2):
        live = mask & (first + 2*second)
        row[live] += (1-c) * (1-a if first else a) * (1-b if second else b)
    return row


def alert_cost(left):
    return 1. + .05*left


def solve(rates, due, assume_independent=False, miss=MISS):
    """V[t,mask] conditions on no automatic verification yet."""
    if not 1 <= due <= H or miss < 0:
        raise ValueError("invalid horizon or loss")
    value, stop = {}, {}
    for t in range(due, -1, -1):
        # A later independent automatic success can avoid loss after channel failure.
        value[t, 0] = miss * prod(1-p for p in rates.verified[t:due])
        for mask in (PRIMARY, BACKUP, BOTH):
            notify = alert_cost(due-t)
            wait = float("inf")
            if t < due:
                row = transition(mask, rates.main[t], rates.spare[t], rates.common[t],
                                 assume_independent)
                wait = (1-rates.verified[t]) * sum(p*value[t+1, m] for m,p in enumerate(row))
            stop[t,mask] = notify <= wait
            value[t,mask] = min(notify, wait)
    return stop, value


@dataclass(frozen=True)
class Path:
    verified: int
    main: int
    spare: int
    common: int

    def available(self, t):
        if t >= self.common:
            return 0
        return int(t < self.main) + 2*int(t < self.spare)


def draw(rates, rng):
    return Path(*(lifetime(seq, rng) for seq in
                  (rates.verified, rates.main, rates.spare, rates.common)))


def decide(method, due, t, mask, separate, table):
    if method == "now" or t == due:
        return True
    if method == "deadline":
        return False
    if method == "early10":
        return t >= due-2
    if method == "first_loss":
        return mask != BOTH
    if method == "guarded" and (not separate or mask != BOTH):
        return True
    if method in ("independent", "fixed_fit", "bellman", "guarded"):
        return table[t,mask]
    raise ValueError(method)


def replay(path, due, ticket, method, table, revision=1, miss=MISS):
    separate = ticket.separated(revision, due)
    armed = BOTH if ticket.active(revision, due) else PRIMARY
    for t in range(due+1):
        if t >= path.verified:
            break
        mask = path.available(t) & armed
        if not mask:
            break
        if decide(method, due, t, mask, separate, table):
            return dict(sent=t, alerts=1, unnecessary=int(path.verified<=due),
                        missed=0, backup=int(mask==BACKUP), cost=alert_cost(due-t))
    loss = int(path.verified > due)
    return dict(sent=None, alerts=0, unnecessary=0, missed=loss, backup=0, cost=loss*miss)
