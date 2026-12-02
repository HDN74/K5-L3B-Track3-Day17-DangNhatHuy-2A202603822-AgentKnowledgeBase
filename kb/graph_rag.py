"""Part 6 — GraphRAG: answer by walking the knowledge graph, not by ranking chunks.

    seeds     entities/symbols named in the question  +  pages BM25 likes best
    expand    breadth-first walk up to `hops`, skipping structural edges and hub nodes
    textualize  typed facts  "head -[REL]-> tail  (source; evidence)"  + best chunk per reached page

Global/community summaries (Edge et al., 2024) are a stretch goal; this is the *local* variant.

    python -m kb.graph_rag "Can I use the 3D view together with map mode?"
    python -m kb.graph_rag --related "map mode"
"""
from __future__ import annotations

import argparse
import re
from collections import deque
from functools import lru_cache

from . import llm
from .flat_rag import generate
from .graph_build import canon, load
from .retriever import get_retriever, tokenize
from collections import Counter, deque
from .crawl import load_pages
SKIP_RELATIONS = {"IN_SECTION", "NEXT", "MEMBER_OF"}   # structural: they connect everything to everything
HUB_DEGREE = 40                                        # do not expand *through* nodes busier than this
MAX_FACTS = 40
MAX_PAGES = 6


@lru_cache(maxsize=1)
def graph():
    return load()


def _label(g, n: str) -> str:
    return g.nodes[n].get("label", n)

@lru_cache(maxsize=1)
def _pages() -> dict[str, dict]:
    return {p["slug"]: p for p in load_pages()}

# --------------------------------------------------------------------------- seeds
def seeds(question: str, g=None, k_pages: int = 3) -> list[str]:
    """Return seed node ids for the question, most specific first, no duplicates:
      1. every Symbol / Entity node whose canonical label occurs in the question
         (match whole words; for single-word labels require length >= 4 to avoid noise),
      2. the pages of the top-`k_pages` BM25 chunks for the question ("page:<slug>").
    """
    g = g or graph()
    q = re.sub(r"\s+", " ", question.lower().replace("()", "")).strip()

    matched: list[tuple[int, str]] = []
    for n, d in g.nodes(data=True):
        if not n.startswith(("sym:", "ent:")):
            continue
        label = canon(d.get("label", ""))
        if not label or (" " not in label and len(label) < 4):
            continue
        # toàn từ: không dính vào ký tự chữ/số hai bên
        if re.search(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])", q):
            matched.append((len(label), n))
    matched.sort(key=lambda t: (-t[0], t[1]))  # nhãn dài (cụ thể) trước, ổn định

    out = [n for _, n in matched]
    for c in get_retriever().search(question, k_pages):
        pid = f"page:{c['slug']}"
        if pid in g:
            out.append(pid)
    return list(dict.fromkeys(out))

# --------------------------------------------------------------------------- expand
def expand(g, start: list[str], hops: int = 2) -> tuple[set[str], list[tuple]]:
    """Breadth-first walk from the seeds over edges in BOTH directions (g.out_edges and
    g.in_edges), up to `hops` steps. Ignore edges whose relation is in SKIP_RELATIONS.
    A node with total degree > HUB_DEGREE may be reached but is not expanded further
    (seeds are always expanded). Returns (visited nodes, list of traversed edges as
    (u, v, data) tuples, each edge once)."""
    seed_set = {n for n in start if n in g}
    visited = set(seed_set)
    frontier = deque((n, 0) for n in dict.fromkeys(start) if n in seed_set)
    seen_edges: set[tuple] = set()
    edges: list[tuple] = []

    while frontier:
        node, depth = frontier.popleft()
        if depth >= hops:
            continue
        if node not in seed_set and g.degree(node) > HUB_DEGREE:
            continue  # tới được nhưng không đi tiếp qua hub
        incident = ([(u, v, k, d, v) for u, v, k, d in g.out_edges(node, keys=True, data=True)]
                    + [(u, v, k, d, u) for u, v, k, d in g.in_edges(node, keys=True, data=True)])
        for u, v, k, d, other in incident:
            if d.get("relation") in SKIP_RELATIONS:
                continue
            if (u, v, k) not in seen_edges:
                seen_edges.add((u, v, k))
                edges.append((u, v, d))
            if other not in visited:
                visited.add(other)
                frontier.append((other, depth + 1))
    return visited, edges

# --------------------------------------------------------------------------- textualize
def _edge_score(d: dict, question_tokens: set[str], g, u, v) -> float:
    """Prefer semantic (llm) edges and edges whose endpoints share words with the question."""
    words = set(tokenize(_label(g, u) + " " + _label(g, v)))
    return {"llm": 3.0, "derived": 1.0}.get(d.get("layer"), 0.5) + len(words & question_tokens)


# --------------------------------------------------------------------------- textualize
def textualize(g, question: str, nodes: set[str], edges: list[tuple]) -> tuple[str, list[str]]:
    """Turn the subgraph into LLM context. Returns (context text, page slugs used).

    * Facts: keep llm-layer and RELATED/LINKS_TO/MENTIONS edges, rank them with _edge_score,
      keep the top MAX_FACTS, one line each:
          Chart.layout -[REQUIRES]-> chart.load   [graph-nexus-api-chart-layout] "evidence..."
      (llm edges carry an evidence quote; other edges just the source slug).
    * Passages: for the reached pages (page:<slug> nodes), rank them by how many kept facts
      cite them, keep MAX_PAGES, and add the best BM25 chunk *from that page* for the question.
      Format passages as "[slug] text" so generate() can cite them.
    """
    qtok = set(tokenize(question))
    keep = [e for e in edges
            if e[2].get("layer") == "llm" or e[2].get("relation") in {"RELATED", "LINKS_TO", "MENTIONS"}]
    keep.sort(key=lambda e: (-_edge_score(e[2], qtok, g, e[0], e[1]), e[0], e[1]))
    keep = keep[:MAX_FACTS]

    lines = []
    for u, v, d in keep:
        line = f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}  [{d.get('source', '')}]"
        if d.get("layer") == "llm" and d.get("evidence"):
            line += f' "{d["evidence"]}"'
        lines.append(line)

    # trang đã tới được, xếp theo số fact trích dẫn, hòa thì theo thứ hạng BM25
    reached = {n.removeprefix("page:") for n in nodes if n.startswith("page:")}
    cites = Counter(d.get("source") for _, _, d in keep)
    chunks = get_retriever().search(question, 40)
    best: dict[str, str] = {}
    rank: dict[str, int] = {}
    for i, c in enumerate(chunks):
        best.setdefault(c["slug"], c["text"])  # chunk đầu tiên = tốt nhất của trang đó
        rank.setdefault(c["slug"], i)
    ordered = sorted(reached, key=lambda s: (-cites.get(s, 0), rank.get(s, len(chunks)), s))[:MAX_PAGES]

    passages, used = [], []
    for slug in ordered:
        text = best.get(slug)
        if text is None and slug in _pages():  # trang không có chunk trong top 40: lấy phần đầu trang
            text = _pages()[slug]["markdown"][:800]
        if text:
            passages.append(f"[{slug}] {text}")
            used.append(slug)

    context = "Facts:\n" + ("\n".join(lines) or "(none)")
    if passages:
        context += "\n\nPassages:\n" + "\n\n".join(passages)
    return context, used
# --------------------------------------------------------------------------- answer
def answer(question: str, hops: int = 2, hybrid: bool = False) -> dict:
    """GraphRAG answer. hybrid=True also appends the flat-RAG top-4 chunks (graph + text)."""
    g = graph()
    start = seeds(question, g)
    nodes, edges = expand(g, start, hops)
    context, pages = textualize(g, question, nodes, edges)
    if hybrid:
        extra = [c for c in get_retriever().search(question, 4) if c["slug"] not in pages]
        context += "\n\n" + "\n\n".join(f"[{c['slug']}] {c['text']}" for c in extra)
        pages += list(dict.fromkeys(c["slug"] for c in extra))
    return {"answer": generate(question, context), "pages": pages, "seeds": start[:10],
            "subgraph": {"nodes": len(nodes), "edges": len(edges)},
            "context_tokens": llm.approx_tokens(context)}


def related(entity: str, g=None) -> list[str]:
    """Every semantic (llm-layer) edge touching an entity, for exploration in class."""
    g = g or graph()
    key = canon(entity)
    nodes = [n for n, d in g.nodes(data=True) if canon(d.get("label", "")) == key]
    out = []
    for n in nodes:
        for u, v, d in list(g.out_edges(n, data=True)) + list(g.in_edges(n, data=True)):
            if d.get("layer") == "llm":
                out.append(f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}  [{d['source']}]")
    return sorted(set(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--related")
    ap.add_argument("--hybrid", action="store_true")
    args = ap.parse_args()
    if args.related:
        print("\n".join(related(args.related)) or "(no semantic edges: did you build with the LLM layer?)")
    else:
        q = " ".join(args.question) or "Can I use the 3D view together with map mode?"
        out = answer(q, hybrid=args.hybrid)
        print(out["answer"], "\n\npages:", ", ".join(out["pages"]))
        print("seeds:", out["seeds"], "| subgraph:", out["subgraph"])
