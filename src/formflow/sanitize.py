"""Input pre-hook: turns an email body into plain text before any model sees it."""

import re
import unicodedata

from bs4 import BeautifulSoup, Comment

_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])", re.I
)
# A small tripwire, not the main defence. The main defence is that the LLM cannot trigger actions.
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(\w+\s+){0,3}(instructions?|prompts?|rules)"
    r"|system prompt|you are now an?\b|</?(system|assistant|email)>",
    re.I,
)


def html_to_text(content: str, content_type: str = "html") -> str:
    if content_type.lower() == "html":
        soup = BeautifulSoup(content, "html.parser")
        for tag in soup(["script", "style", "head", "template", "noscript", "iframe", "object"]):
            tag.decompose()
        for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
            comment.extract()
        for tag in soup.find_all(True):
            if not tag.decomposed and (
                tag.has_attr("hidden") or _HIDDEN_STYLE.search(str(tag.get("style", "")))
            ):
                tag.decompose()
        # Keep a form's "label | value" table rows on one line. Innermost first for nested tables.
        for row in reversed(soup.find_all("tr")):
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"], recursive=False)]
            if len(cells) == 2 and not row.find("table"):
                row.replace_with(f"\n{cells[0].rstrip(':')}: {cells[1]}\n")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "tr"]):
            block.append("\n")
        content = soup.get_text()
    content = unicodedata.normalize("NFKC", content)
    # Remove control and invisible characters (zero-width, bidi overrides).
    content = "".join(c for c in content if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf"))
    lines = (re.sub(r"\s+", " ", line).strip() for line in content.split("\n"))
    return "\n".join(line for line in lines if line)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))
