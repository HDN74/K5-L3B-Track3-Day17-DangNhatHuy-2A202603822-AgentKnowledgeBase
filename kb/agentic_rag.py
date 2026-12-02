"""Part 3 — Agentic retrieval with a *sufficient context* check.

Flat RAG retrieves once and hopes. Here a cheap controller model looks at the evidence
gathered so far and decides (Joren et al., "Sufficient Context", ICLR 2025):

    sufficient?  -> answer
    otherwise    -> one more action: search(new query) | open_page(slug) | follow_links(slug)

until the evidence is sufficient or the step budget runs out.

    python -m kb.agentic_rag "Can I use the 3D view together with map mode?"
"""
from __future__ import annotations

import json
import sys
from functools import lru_cache

from . import llm
from .crawl import load_pages
from .flat_rag import format_chunks, generate
from .retriever import get_retriever

MAX_EVIDENCE_CHARS = 14000      # what the controller and the generator get to see
PAGE_CHARS = 5000               # open_page truncates long pages

JUDGE_SYSTEM = """You control retrieval for a question-answering agent over the Graph Nexus SDK docs.
Look at the question and the evidence collected so far. Evidence is SUFFICIENT only if a careful reader
could answer EVERY part of the question from it alone, without guessing.

Reply with one JSON object and nothing else:
{"sufficient": true|false,
 "missing": "<which part of the question is not yet supported; empty if sufficient>",
 "action": "answer" | "search" | "open_page" | "follow_links",
 "arg": "<search query, or a page slug from the evidence>"}

Actions:
- search: keyword search with a NEW query (name the API symbol or feature for the missing part).
- open_page: read the full page when a snippet is cut off or a section is clearly relevant.
- follow_links: list the pages a given page links to, when the answer is probably one hop away.
- answer: only when sufficient.
Tips: multi-part questions usually need one search per part. For "does X need / support Y" questions,
look for a second page that confirms or contradicts the first. Never repeat a previous action."""


@lru_cache(maxsize=1)
def _pages() -> dict[str, dict]:
    return {p["slug"]: p for p in load_pages()}


# --------------------------------------------------------------------------- tools
def tool_search(query: str, k: int = 4) -> list[dict]:
    return [{"id": c["id"], "slug": c["slug"], "text": c["text"]} for c in get_retriever().search(query, k)]


def tool_open_page(slug: str) -> list[dict]:
    page = _pages().get(slug.strip().strip("[]"))
    if not page:
        return []
    return [{"id": f"{page['slug']}#page", "slug": page["slug"],
             "text": f"{page['title']} (full page)\n\n{page['markdown'][:PAGE_CHARS]}"}]


def tool_follow_links(slug: str) -> list[dict]:
    page = _pages().get(slug.strip().strip("[]"))
    if not page:
        return []
    lines = [f"- {s}: {_pages()[s]['title']}" for s in page["links"] if s in _pages()]
    if page.get("next") in _pages():
        lines.append(f"- {page['next']}: {_pages()[page['next']]['title']} (next page)")
    return [{"id": f"{page['slug']}#links", "slug": page["slug"],
             "text": f"Pages linked from {page['slug']}:\n" + "\n".join(lines)}]


TOOLS = {"search": tool_search, "open_page": tool_open_page, "follow_links": tool_follow_links}


def _context(evidence: dict[str, dict]) -> str:
    text = format_chunks(list(evidence.values()))
    return text[-MAX_EVIDENCE_CHARS:] if len(text) > MAX_EVIDENCE_CHARS else text


# --------------------------------------------------------------------------- agent
def _parse_verdict(raw: str) -> dict:
    """Parse the controller's reply into a normalized verdict dict."""
    raw = (raw or "").strip()
    start, end = raw.find("{"), raw.rfind("}")  # chịu được ```json ... ``` hoặc lời dẫn thừa
    try:
        data = json.loads(raw[start:end + 1])
        if not isinstance(data, dict):
            data = {}
    except (ValueError, TypeError):
        data = {}

    sufficient = data.get("sufficient") is True
    action = str(data.get("action", "")).strip()
    if sufficient or action not in TOOLS:
        # đủ bằng chứng, hoặc action không hợp lệ/không parse được: dừng và trả lời
        action = "answer"
    return {
        "sufficient": sufficient,
        "missing": str(data.get("missing") or ""),
        "action": action,
        "arg": str(data.get("arg") or "").strip(),
    }

def judge(question: str, evidence: dict[str, dict], history: list[dict]) -> dict:
    """Ask the fast model for a sufficiency verdict + next action. Always returns a dict with
    keys sufficient (bool), missing (str), action (str), arg (str)."""
    previous = "\n".join(f"- {h['action']}({h['arg']})" for h in history
                         if h["action"] != "answer") or "(none)"
    user = (
        f"Question: {question}\n\n"
        f"Previous actions (do not repeat them):\n{previous}\n\n"
        f"Evidence collected so far:\n{_context(evidence) or '(none)'}"
    )
    try:
        raw = llm.chat(user, system=JUDGE_SYSTEM, tier="fast", max_tokens=300)
    except Exception as e:
        # không nuốt lỗi im lặng (thiếu API key, hết quota, ...): cảnh báo rồi coi như không parse được
        print(f"[judge] llm.chat failed: {e!r}", file=sys.stderr)
        raw = ""
    return _parse_verdict(raw)


def answer(question: str, max_steps: int = 4) -> dict:
    """Run the loop. Returns {answer, pages, steps, sufficient, trace, context_tokens}.

    1. Start with tool_search(question).
    2. Up to max_steps times: verdict = judge(...); append it to the trace; stop if it says answer;
       otherwise run TOOLS[action](arg) and add new items to the evidence (dedupe by id).
       If an action adds nothing new, stop (the agent is stuck).
    3. generate(question, context). Record whether the last verdict was sufficient: that is the
       signal for *selective generation* (you may abstain when it is False).
    """
    evidence: dict[str, dict] = {}

    def add(items: list[dict]) -> int:
        new = 0
        for it in items:
            if it["id"] not in evidence:
                evidence[it["id"]] = it
                new += 1
        return new

    add(tool_search(question))

    trace: list[dict] = []
    for _ in range(max_steps):
        verdict = judge(question, evidence, trace)
        verdict["added"] = 0  # số mục bằng chứng mới do hành động của bước này thêm vào
        trace.append(verdict)
        if verdict["sufficient"] or verdict["action"] == "answer":
            break
        verdict["added"] = add(TOOLS[verdict["action"]](verdict["arg"]))
        if verdict["added"] == 0:
            break  # action không thêm gì mới: agent bị kẹt

    context = _context(evidence)
    pages = list(dict.fromkeys(
        e["slug"] for e in evidence.values() if not e["id"].endswith("#links")
    ))
    return {
        "answer": generate(question, context),
        "pages": pages,
        "steps": len(trace),
        "sufficient": bool(trace and trace[-1]["sufficient"]),
        "trace": trace,
        "context_tokens": len(context) // 4,  # ước lượng thô ~4 ký tự/token
    }

if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "Can I use the 3D view together with map mode?"
    out = answer(q)
    for i, t in enumerate(out["trace"], 1):
        print(f"step {i}: sufficient={t['sufficient']} -> {t['action']}({t['arg']})  missing: {t['missing'][:80]}")
    print("\n" + out["answer"])
    print("\npages:", ", ".join(out["pages"]))
    print(json.dumps({k: out[k] for k in ("steps", "sufficient", "context_tokens")}))
