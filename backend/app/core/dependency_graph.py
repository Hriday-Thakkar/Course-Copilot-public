"""Dependency ordering for agents that declare `optional_upstream_agents`.

Pure graph logic with no database or registry access, so the orchestrator can
use it to order runs and the tests can exercise it directly. An edge
`a -> b` here means "a lists b as an upstream" (a depends on b).
"""

import heapq
from collections.abc import Container, Mapping, Sequence


class DependencyCycleError(ValueError):
    """The upstream declarations form a cycle; the message names it."""


def dependency_closure(
    root: str,
    upstreams_of: Mapping[str, Sequence[str]],
    installed: Container[str],
) -> list[str]:
    """Installed upstreams reachable from `root`, leaf-first, each exactly once.

    `root` itself is not in the result. An agent always appears after all of
    its own installed upstreams, so running the list in order means every
    agent's upstreams are done before it. Agents that don't depend on each
    other come out in sorted order, which keeps the result deterministic.

    Upstream ids that aren't installed are skipped (an optional upstream that
    isn't there is simply absent), and a repeated id in one list counts once.
    A self-listed id is a real edge and is reported as a cycle. Raises
    DependencyCycleError, naming the cycle, when the reachable agents contain
    one, including when `root` only depends on a cycle.

    Iterative throughout, so depth is not limited by the recursion limit.
    """
    graph = _reachable_graph(root, upstreams_of, installed)

    # Kahn's algorithm. A node is ready once all its upstreams are placed.
    waiting_on = {node: len(ups) for node, ups in graph.items()}
    dependents: dict[str, list[str]] = {node: [] for node in graph}
    for node, ups in graph.items():
        for up in ups:
            dependents[up].append(node)

    ready = [node for node, count in waiting_on.items() if count == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for dependent in dependents[node]:
            waiting_on[dependent] -= 1
            if waiting_on[dependent] == 0:
                heapq.heappush(ready, dependent)

    if len(order) < len(graph):
        placed = set(order)
        stuck = {node for node in graph if node not in placed}
        raise DependencyCycleError(_describe_cycle(graph, stuck))

    return [node for node in order if node != root]


def _reachable_graph(
    root: str,
    upstreams_of: Mapping[str, Sequence[str]],
    installed: Container[str],
) -> dict[str, list[str]]:
    """The subgraph reachable from `root`: node -> its installed upstreams."""
    graph: dict[str, list[str]] = {}
    pending = [root]
    while pending:
        node = pending.pop()
        if node in graph:
            continue
        ups = [
            up
            for up in dict.fromkeys(upstreams_of.get(node, ()))
            if up == root or up in installed
        ]
        graph[node] = ups
        pending.extend(ups)
    return graph


def _describe_cycle(graph: Mapping[str, Sequence[str]], stuck: set[str]) -> str:
    """Name one cycle among the nodes Kahn's algorithm could not place.

    Every stuck node has at least one stuck upstream, so following the
    smallest stuck upstream from the smallest stuck node must revisit a node.
    The path from that node's first visit is the cycle itself; anything before
    it (an agent that merely depends on the cycle) is left out.
    """
    path: list[str] = []
    position: dict[str, int] = {}
    node = min(stuck)
    while node not in position:
        position[node] = len(path)
        path.append(node)
        node = min(up for up in graph[node] if up in stuck)
    cycle = path[position[node] :] + [node]
    return "dependency cycle: " + " -> ".join(cycle)
