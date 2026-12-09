"""One dependency graph over code, DB and config objects (ARCHITECTURE §4.3).

Edges point from the dependent to the dependency: ``points.ts → tier.ts``
(imports), ``calc_points → get_tier_multiplier`` (calls), ``route.ts →
loyalty.post_transaction`` (code → DB), ``route.ts → POINTS_EXPIRY_DAYS``.

Paths keep **one direction**. Two objects that both import ``lib/db.ts`` are
not connected through it, because the path would go forward and then
backward. Otherwise every shared utility would connect everything.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable
from typing import Literal

from deployrisk.engine.model import Edge, ObjectKey, Snapshot

type Path = tuple[ObjectKey, ...]  # nodes in edge direction: path[0] → path[1] → …


class Graph:
    def __init__(self, edges: Iterable[Edge] = ()) -> None:
        self._out: dict[ObjectKey, set[ObjectKey]] = {}
        self._in: dict[ObjectKey, set[ObjectKey]] = {}
        self.edges: set[Edge] = set()
        for edge in edges:
            self.add(edge)

    @classmethod
    def of(cls, *snapshots: Snapshot | None, extra: Iterable[Edge] = ()) -> Graph:
        """The union of the snapshots' edges, plus ``extra`` (e.g. code → DB links)."""
        graph = cls(extra)
        for snapshot in snapshots:
            if snapshot is not None:
                for edge in snapshot.edges:
                    graph.add(edge)
        return graph

    def add(self, edge: Edge) -> None:
        self.edges.add(edge)
        self._out.setdefault(edge.src, set()).add(edge.dst)
        self._in.setdefault(edge.dst, set()).add(edge.src)

    def dependencies(self, key: ObjectKey) -> set[ObjectKey]:
        return set(self._out.get(key, ()))

    def dependents(self, key: ObjectKey) -> set[ObjectKey]:
        return set(self._in.get(key, ()))

    def path(self, start: ObjectKey, targets: Collection[ObjectKey], max_hops: int) -> Path | None:
        """Shortest one-direction path between ``start`` and any of ``targets``.

        Either ``start ⇒ … ⇒ target`` (start depends on a target) or
        ``target ⇒ … ⇒ start`` (a target depends on start), at most ``max_hops``
        edges. Returned in edge direction. Ties go to the path where start
        depends on the target, then to the smaller node keys.
        """
        if start in targets:
            return (start,)
        forward = self._bfs(start, targets, max_hops, "out")
        backward = self._bfs(start, targets, max_hops, "in")
        if backward is not None:
            backward = tuple(reversed(backward))
        if forward is None or (backward is not None and len(backward) < len(forward)):
            return backward
        return forward

    def _bfs(
        self, start: ObjectKey, targets: Collection[ObjectKey], max_hops: int,
        direction: Literal["out", "in"],
    ) -> Path | None:  # fmt: skip
        adjacency = self._out if direction == "out" else self._in
        queue: deque[Path] = deque([(start,)])
        seen = {start}
        while queue:
            path = queue.popleft()
            if len(path) - 1 >= max_hops:
                continue
            for nxt in sorted(adjacency.get(path[-1], ())):
                if nxt in seen:
                    continue
                if nxt in targets:
                    return (*path, nxt)
                seen.add(nxt)
                queue.append((*path, nxt))
        return None


def format_path(path: Path) -> str:
    return " → ".join(k.display() for k in path)
