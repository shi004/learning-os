"""Deterministic layout helpers for prerequisite graphs."""

from collections import defaultdict, deque
from collections.abc import Iterable, Mapping

Edge = tuple[str, str]


def _adjacency(concept_ids, prerequisite_edges):
    children = {key: set() for key in sorted(set(concept_ids))}
    parents = {key: set() for key in children}
    for source, target in prerequisite_edges:
        if source in children and target in children and source != target:
            children[source].add(target)
            parents[target].add(source)
    return children, parents


def _sccs(children, parents):
    visited, finished = set(), []
    for key in children:
        if key in visited:
            continue
        visited.add(key)
        stack = [(key, iter(sorted(children[key])))]
        while stack:
            node, successors = stack[-1]
            successor = next(successors, None)
            if successor is None:
                stack.pop()
                finished.append(node)
            elif successor not in visited:
                visited.add(successor)
                stack.append((successor, iter(sorted(children[successor]))))

    components, groups = {}, []
    for key in reversed(finished):
        if key in components:
            continue
        index = len(groups)
        group = [key]
        components[key] = index
        for node in group:
            for parent in sorted(parents[node]):
                if parent not in components:
                    components[parent] = index
                    group.append(parent)
        groups.append(group)
    return components, groups


def topological_layers(
    concept_ids: Iterable[str], prerequisite_edges: Iterable[Edge],
) -> dict[str, int]:
    """Place strongly connected nodes together, then layer by longest path."""
    children, parents = _adjacency(concept_ids, prerequisite_edges)
    components, groups = _sccs(children, parents)

    levels = [0] * len(groups)
    for index, group in enumerate(groups):
        levels[index] = max((
            levels[components[parent]] + 1
            for key in group for parent in parents[key] if components[parent] != index
        ), default=0)
    return {key: levels[components[key]] for key in children}


def transitive_reduction(
    concept_ids: Iterable[str], prerequisite_edges: Iterable[Edge],
) -> tuple[list[Edge], set[Edge]]:
    """Flag direct edges for which the condensation graph provides an indirect path.

    SCC-aware: an edge (u, v) is marked transitive only if there is an intermediate
    successor w in a strictly distinct SCC (comp[w] != comp[u] and comp[w] != comp[v])
    that can still reach v. This preserves full reachability even if corrupted data
    contains cycles while matching exact transitive reduction on DAGs.
    """
    children, parents = _adjacency(concept_ids, prerequisite_edges)
    components, _ = _sccs(children, parents)
    transitive = set()
    for source, successors in children.items():
        if len(successors) < 2:
            continue
        src_comp = components[source]
        for first in successors:
            first_comp = components[first]
            if first_comp == src_comp:
                continue
            remaining = {
                target for target in successors
                if target != first and components[target] != first_comp and components[target] != src_comp
            }
            if not remaining:
                continue
            queue = deque([first])
            seen = {source, first}
            while queue and remaining:
                for target in children[queue.popleft()] - seen:
                    seen.add(target)
                    queue.append(target)
                    if target in remaining:
                        remaining.remove(target)
                        transitive.add((source, target))
    return [(source, target) for source, successors in children.items()
            for target in sorted(successors) if (source, target) not in transitive], transitive


def order_layers_barycenter(
    concept_ids: Iterable[str], layers: Mapping[str, int],
    prerequisite_edges: Iterable[Edge], sweeps: int = 4,
) -> dict[str, int]:
    """Order rows using alternating passes over earlier and later neighbors."""
    children, parents = _adjacency(concept_ids, prerequisite_edges)
    groups = defaultdict(list)
    for key in children:
        groups[layers[key]].append(key)
    rows = {key: row for group in groups.values() for row, key in enumerate(group)}
    levels = sorted(groups)

    def sweep(levels, neighbors, direction):
        def barycenter(key):
            indices = [rows[neighbor] for neighbor in neighbors[key]
                       if (layers[key] - layers[neighbor]) * direction > 0]
            return (sum(indices) / len(indices) if indices else rows[key], key)

        for level in levels:
            groups[level].sort(key=barycenter)
            rows.update((key, row) for row, key in enumerate(groups[level]))

    for _ in range(sweeps):
        sweep(levels, parents, 1)
        sweep(reversed(levels), children, -1)
    return rows
