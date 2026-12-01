"""Read-only check that the OMC constitution stays connected to its readers.

It verifies the document's own structure and the paths that lead an agent to
it. It does not judge whether any work complied with an article.
"""
import json
from pathlib import Path
import re

CONSTITUTION = "docs/OMC_CONSTITUTION.md"
ENTRY = "AGENTS.md"
OPERATING_MODEL = "docs/OMC_OPERATING_MODEL.md"
ROUTES = "docs/agent-rules/routes.json"
MAP_HEADING = "헌법을 다음 작업에서 읽는 연결"
HEADER = re.compile(r"^v(\d+)\.(\d+) · (\d{4}-\d{2}-\d{2}) · ", re.M)
ARTICLE = re.compile(r'^<a id="([a-z0-9-]+)"></a>\n## 제(\d+)조 ', re.M)
LINK = re.compile(r"\]\(([^)\s]+)\)")
RECORD_DATE = re.compile(r"records/(\d{4}-\d{2}-\d{2})/")


def links(text):
    return [target for target in LINK.findall(text) if "://" not in target]


def check_constitution(root):
    root = Path(root)
    problems = []
    try:
        text = (root / CONSTITUTION).read_text(encoding="utf-8")
    except OSError:
        return {"ok": False, "articles": 0, "links": 0, "errors": ["Constitution unreadable: " + CONSTITUTION]}

    header = HEADER.search(text)
    cited = RECORD_DATE.findall(text)
    if header is None:
        problems.append("Constitution version line missing")
    elif cited and header.group(3) < max(cited):
        problems.append(f"Constitution version date {header.group(3)} precedes cited source {max(cited)}")

    articles = [(int(number), anchor) for anchor, number in ARTICLE.findall(text)]
    numbers = [number for number, _ in articles]
    if not numbers or numbers != list(range(1, len(numbers) + 1)):
        problems.append("Constitution articles are not numbered 1..N with anchors")
    if len(re.findall(r"^## 제\d+조 ", text, re.M)) != len(articles):
        problems.append("Constitution article without an anchor")

    targets = links(text)
    for target in targets:
        name, _, anchor = target.partition("#")
        path = (root / CONSTITUTION).parent / name if name else root / CONSTITUTION
        if not path.is_file():
            problems.append("Constitution link target missing: " + target)
        elif anchor and f'id="{anchor}"' not in path.read_text(encoding="utf-8"):
            problems.append("Constitution link anchor missing: " + target)

    try:
        entry = (root / ENTRY).read_text(encoding="utf-8")
    except OSError:
        entry = ""
    if CONSTITUTION not in links(entry):
        problems.append(f"{ENTRY} does not link {CONSTITUTION}")

    try:
        model = (root / OPERATING_MODEL).read_text(encoding="utf-8")
    except OSError:
        model = ""
    section = re.search(r"^## [^\n]*" + re.escape(MAP_HEADING) + r"\n(.*?)(?=^## |\Z)", model, re.M | re.S)
    rows = sorted(int(n) for n in re.findall(r"^\| (\d+) ", section.group(1), re.M)) if section else []
    if rows != numbers:
        problems.append(f"{OPERATING_MODEL} article map rows {rows} differ from constitution articles {numbers}")
    anchors = {anchor for _, anchor in articles}
    for target in links(model):
        name, _, anchor = target.partition("#")
        if name == "OMC_CONSTITUTION.md" and anchor and anchor not in anchors:
            problems.append(f"{OPERATING_MODEL} links missing constitution anchor: {anchor}")

    # Every routed task selects the whole constitution, not only the AGENTS.md link.
    try:
        routes = json.loads((root / ROUTES).read_bytes())
        whole = {node["id"] for node in routes["nodes"] if node.get("type") == "Source"
                 and node.get("path") == CONSTITUTION and node.get("section", "@body") == "@body"}
        routed = any(edge.get("from") == "task:base" and edge.get("type") == "REQUIRES" and edge.get("to") in whole
                     for edge in routes["edges"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        routed = False
    if not routed:
        problems.append(f"{ROUTES} does not require {CONSTITUTION} for task:base")

    return {"ok": not problems, "version": header.group(0).split(" · ")[0] if header else None,
            "articles": len(articles), "links": len(targets), "errors": problems,
            "scope": "DOCUMENT_STRUCTURE_AND_READ_PATHS; not compliance of any work with an article"}
