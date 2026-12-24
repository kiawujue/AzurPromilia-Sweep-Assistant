"""Editable edges shared by the chest map, scheduler and collector."""
from collections import defaultdict
from copy import deepcopy
from itertools import pairwise

from following import XYZ
from system_path import Edge, Knot
from task_paths import TaskShape


def pair(a, b):
    return (a, b) if isinstance(a, str) else (b, a) if isinstance(b, str) else tuple(sorted((a,b)))


def segments(board, active):
    # Include temporary global bridges only if today's actual route uses them.
    def used(path):
        return any(frozenset(p) in active for p in pairwise(path))

    for n, entries in board.entries.items():
        for k, path in entries.items():
            if path in board.candidates[n] or used(path):
                yield (f"p{n}", k), path
    chosen = {}
    for a, connections in board.network.items():
        for b,path in connections.items():
            key = pair(a,b)
            if used(path) or (key in board.neighbors and key not in chosen):
                chosen[key] = ((a,b),path)
    yield from chosen.values()


def install(board):
    """Apply only edited edges. New radius candidates remain automatic."""
    data = board.doc.get("network", {})
    if not data:
        return
    for a,b in data["removed"]:
        if isinstance(a,str):
            board.entries.get(int(a[1:]),{}).pop(b,None)
        else:
            board.neighbors.pop(pair(a,b),None)
            board.network.get(a,{}).pop(b,None)
            board.network.get(b,{}).pop(a,None)
    vertices = {int(k):XYZ(*v) for k,v in data["vertices"].items()}
    boxes = {**board.boxes, **board.extra}
    for key in vertices:
        if key >= 0:
            raise ValueError("宝箱路线顶点编号无效")
        board.network[key] = {}

    def point(k):
        if isinstance(k,str):
            return board.nodes[int(k[1:])]
        return vertices[k] if k < 0 else board.anchors.get(k,boxes.get(k))

    for a,b,left,right in data["edges"]:
        start, end = point(a), point(b)
        if start is None or end is None:
            continue  # A live-only chest may be absent today.
        edge = Edge("", [Knot(start.x,start.y,start.z,right=tuple(left)),
                         Knot(end.x,end.y,end.z,left=tuple(right))], isinstance(a,str))
        edge.rebuild()
        path = tuple(edge.points)
        if edge.transfer:
            board.entries[int(a[1:])][b] = path
        else:
            board.network[a][b] = path
            board.network[b][a] = path[::-1]
            board.neighbors[pair(a,b)] = path


class ChestGraph(TaskShape):
    editing_old = False
    shortcut = None

    def __init__(self, board, legs):
        super().__init__(board.world,0,"chests",[],{},recording=({},{"schema":3}))
        self.movable_stops = True
        self.pads = {(n.x,n.y,n.z):n.id for n in board.nodes.values()}
        self.original = {}
        self.active_paths = set()
        for leg in legs:
            if leg.recording:
                for a,b in pairwise(leg.recording.points):
                    self.active_paths.add(frozenset((a,b)))
        stations = {k:Knot(b.x,b.y,b.z,line=k) for k,b in {**board.boxes,**board.extra}.items()}
        self.catalogue = {k:v.point() for k,v in stations.items()}
        for k,p in board.anchors.items():
            if k in stations:
                stations[k] = Knot(p.x,p.y,p.z,line=k)
        pads = {f"p{n.id}":Knot(n.x,n.y,n.z,warp=True) for n in board.nodes.values()}
        data = self.previous = board.doc.get("network", {})
        vertices = {int(k):Knot(*v) for k,v in data.get("vertices",{}).items()}
        self.vertices = list(vertices.values())
        knots = {**stations, **pads, **vertices}
        handles = {pair(a,b):(a,l,r) for a,b,l,r in data.get("edges",[])}
        self.manual = set(handles)
        graph = dict(segments(board,self.active_paths))
        for k,edge in zip(board.boxes,board.shape.edges):
            if board.shape.changed(edge):
                origin = f"p{board.origins[k]}" if k in board.origins else edge.knots[0].line
                graph.pop((k,origin),None)
                graph[origin,k] = edge.points
        for name,edge in board.links.items():
            a,b = map(int,name.split(">"))
            graph.pop((b,a),None)
            graph[a,b] = edge.points
        for (a,b),path in graph.items():
            key = pair(a,b)
            start,end = knots[a],knots[b]
            if key in handles:
                src,left,right = handles[key]
                if src != a:
                    start,end = end,start
                start.right,end.left = tuple(left),tuple(right)
                middle = []
            else:
                middle = [Knot(p.x,p.y,p.z) for p in path[1:-1]]
            edge = Edge(key,[start,*middle,end],start.warp)
            edge.rebuild()
            self.edges.append(edge)
            self.original[key] = self.signature(edge)
        # Give isolated candidates a hit target even when both radii are zero.
        self.edges.extend(Edge(("station",k),[v],False) for k,v in stations.items())
        self.refresh_pads()
        self.initial = deepcopy((self.edges,self.vertices,self.extra_pads))
        self.required = self.reachable() | set(board.active) | set(board.extra)
        self.saved_geometry = self.geometry()
        self.drawing = False

    @staticmethod
    def signature(edge):
        return tuple(k.geometry() for k in edge.knots)

    def changed(self,edge):
        return self.original.get(edge.key) != self.signature(edge)

    def reset(self):
        self.checkpoint()
        self.edges,self.vertices,self.extra_pads = deepcopy(self.initial)
        self.wires.clear()
        self.cuts.clear()
        self.clear_pick()

    def delete(self):
        k = self.active
        if k in self.vertices and not self.drawing and self.degree(k) == 2:
            ends = [b if a is k else a for a,b,_,_ in self.lines() if k in (a,b)]
            super().delete()
            if not all(v.warp for v in ends):
                self.wires.append(tuple(ends))
            return
        super().delete()

    def reachable(self):
        adj = defaultdict(set)
        for a,b,_,_ in self.lines():
            adj[a].add(b)
            adj[b].add(a)
        stack = [k for k in adj if k.warp]
        seen = set()
        while stack:
            k = stack.pop()
            if k not in seen:
                seen.add(k)
                stack.extend(adj[k])
        return {k.line for k in seen if k.line is not None}

    def document(self):
        self.validate()
        self.gaps.clear()
        missing = self.required - self.reachable()
        self.gaps.update(k for e in self.edges for k in e.knots if k.line in missing)
        lines = list(self.lines())
        adj = defaultdict(set)
        for a,b,_,_ in lines:
            adj[a].add(b)
            adj[b].add(a)
        # Ignore components made solely from unused pen vertices.
        useful = set()
        stack = [k for k in adj if k.line is not None]
        while stack:
            k = stack.pop()
            if k not in useful:
                useful.add(k)
                stack.extend(v for v in adj[k] if not v.warp)
        self.gaps.update(k for k in useful if k.vertex and len(adj[k]) < 2)
        if missing:
            self.gaps.update(k for k in useful if k.line in missing)
        if self.gaps or missing:
            raise ValueError("存在断点或孤立宝箱，请检查红圈并接回传送点")
        old = self.previous
        removed = {tuple(x) for x in old.get("removed",[])}
        changed = {e.key for e in self.edges if len(e.knots)>1 and self.changed(e)}
        changed.update(key for key,_ in self.cuts)
        changed.update(self.manual)
        removed.update(key for key in changed if all(isinstance(n,str) or n>0 for n in key))
        anchors = dict(old.get("anchors",{}))
        for e in self.edges:
            if len(e.knots) == 1:
                k = e.knots[0]
                if self.original_position(k):
                    anchors[str(k.line)] = list(k.geometry()[:3])
                else:
                    anchors.pop(str(k.line),None)
        ids, vertices, edges = {}, {}, []

        def ident(k):
            if k.warp:
                return f"p{self.pads[k.geometry()[:3]]}"
            if k.line is not None:
                return k.line
            if k not in ids:
                ids[k] = -len(ids)-1
                vertices[str(ids[k])] = [k.x,k.y,k.z]
            return ids[k]

        for a,b,edge,i in lines:
            if edge and edge.key not in changed:
                continue
            if a not in useful and b not in useful:
                continue
            left,right = (a.right,b.left) if edge else self.wire_handles(a,b)
            if b.warp:
                a,b,left,right = b,a,right,left
            edges.append([ident(a),ident(b),left,right])
        return {"removed":sorted(removed,key=str),"vertices":vertices,"edges":edges,"anchors":anchors}

    def profile_edges(self):
        for a,b,edge,i in self.lines():
            if edge:
                yield Edge("",[a,b],edge.transfer and i == 0,[edge.samples[i]])
            else:
                yield Edge("",[a,b],a.warp,self.wire_curve(i).samples)

    def save_network(self):
        import daily_chests
        import sharing
        doc = daily_chests.read(self.world)
        data = self.document()
        for a,b in data["removed"]:
            if isinstance(a,int):
                doc["links"].pop(daily_chests.shortcut(a,b),None)
                doc["links"].pop(daily_chests.shortcut(b,a),None)
        doc["network"] = data
        # Rebuild before committing, just like the import path.
        daily_chests.Board(self.world, {}, {}, data=doc)
        file = daily_chests.filename(self.world)
        file.parent.mkdir(parents=True,exist_ok=True)
        sharing.write_json(file,doc)


class ShortcutGraph(TaskShape):
    """A shortcut has two fixed chest endpoints and an editable path between them."""
    editing_old = False

    def __init__(self, template):
        super().__init__(template=template, single=True)
        self.drawing = False
        self.template = template
        self.pads = {self.edges[0].knots[0].geometry()[:3]:0}

    def save_network(self):
        import daily_chests
        self.apply_lines()
        self.validate()
        self.template.edges = self.edges
        self.template.edges[0].transfer = False
        daily_chests.save(self.template)

    def profile_edges(self):
        yield from ChestGraph.profile_edges(self)
