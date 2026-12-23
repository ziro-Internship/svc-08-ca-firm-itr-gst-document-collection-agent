"""Local knowledge-base retrieval for ITR/GST guidance."""

import re
from pathlib import Path

from langchain_core.tools import tool


KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge_base"

STOP_WORDS = {
    "what", "are", "the", "for", "and", "with", "how",
    "can", "does", "from", "about", "which", "should",
    "need", "required", "requirements", "please", "tell",
    "me", "you", "your", "this", "that",
}


def _tokenize(text: str) -> set[str]:
    return {
        word.lower()
        for word in re.findall(r"[a-zA-Z0-9]+", text)
        if len(word) > 2 and word.lower() not in STOP_WORDS
    }


def _load_sections():
    sections = []

    if not KNOWLEDGE_DIR.exists():
        return sections

    for file_path in KNOWLEDGE_DIR.glob("*.md"):
        content = file_path.read_text(encoding="utf-8")
        title = content.splitlines()[0].lstrip("# ").strip()

        parts = re.split(r"(?=^## )", content, flags=re.MULTILINE)

        for part in parts:
            part = part.strip()

            if part:
                sections.append({
                    "source": file_path.name,
                    "title": title,
                    "content": part,
                })

    return sections


@tool
def search_knowledge_base(query: str) -> str:
    """Search internal ITR, GST and document verification SOPs."""

    query_words = _tokenize(query)

    if not query_words:
        return "Please provide a specific knowledge-base search query."

    sections = _load_sections()

    if not sections:
        return "The knowledge base is empty or unavailable."

    results = []

    for section in sections:
        section_words = _tokenize(section["content"])
        title_words = _tokenize(section["title"])
        filename_words = _tokenize(section["source"])

        matches = query_words.intersection(section_words)

        score = len(matches)
        score += 3 * len(query_words.intersection(title_words))
        score += 2 * len(query_words.intersection(filename_words))

        if score > 0:
            results.append({
                "score": score,
                "source": section["source"],
                "content": section["content"],
            })

    results.sort(key=lambda item: item["score"], reverse=True)

    if not results:
        return "No relevant information was found in the internal knowledge base."

    output = ["Relevant internal knowledge-base information:"]

    for result in results[:3]:
        output.append(
            f"\nSource: {result['source']}\n{result['content']}"
        )

    return "\n".join(output)