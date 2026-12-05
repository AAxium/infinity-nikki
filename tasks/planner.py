"""Exhaustive minimum-time wish selection, including shared task credit."""
from itertools import combinations


def fastest_plan(points, current, actions, target=500, energy=350, mandatory=()):
    """Return all feasible subsets sorted by estimated time, then stamina cost.

    Each action has name, seconds, covers (wish IDs), energy and optional group.
    A wish grants its points once even if several actions cover it. Group entry
    overhead is charged once per selected group. Times are estimates supplied by
    the caller, never presented as measured run times.
    """
    feasible = []
    for count in range(len(actions)+1):
        for subset in combinations(actions, count):
            names = {a['name'] for a in subset}
            if not set(mandatory) <= names:
                continue
            spent = sum(a.get('energy', 0) for a in subset)
            if spent > energy:
                continue
            covered = set().union(*(set(a.get('covers', ())) for a in subset))
            score = current + sum(points[k] for k in covered)
            if score < target:
                continue
            groups = {}
            for a in subset:
                group = a.get('group')
                if group:
                    groups[group] = max(groups.get(group, 0), a.get('entry_seconds', 0))
            seconds = sum(a['seconds'] for a in subset) + sum(groups.values())
            feasible.append({'actions': [a['name'] for a in subset], 'score': score,
                             'seconds_estimate': seconds, 'energy': spent})
    return sorted(feasible, key=lambda p: (p['seconds_estimate'], p['energy'], len(p['actions'])))
