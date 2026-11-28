"""Dual-engine DOM abstraction: uses C/Lexbor `selectolax` when available, falls back to BS4+lxml."""

from __future__ import annotations

from typing import List, Optional

try:
    from selectolax.parser import HTMLParser as _SelectolaxParser  # type: ignore

    HAS_SELECTOLAX = True
except Exception:
    _SelectolaxParser = None
    HAS_SELECTOLAX = False

from bs4 import BeautifulSoup


class FastNode:
    """Unified lightweight DOM node wrapper across selectolax and BeautifulSoup."""

    __slots__ = ("_node", "_backend")

    def __init__(self, node, backend: str) -> None:
        self._node = node
        self._backend = backend

    def text(self, strip: bool = True) -> str:
        if self._backend == "selectolax":
            return self._node.text(separator=" ", strip=strip)
        return self._node.get_text(" ", strip=strip)

    def attr(self, name: str) -> Optional[str]:
        if self._backend == "selectolax":
            return self._node.attributes.get(name)
        val = self._node.get(name)
        if isinstance(val, list):
            return " ".join(val)
        return str(val) if val is not None else None


class FastDOM:
    """High-performance HTML parser facade (selectolax primary, BS4+lxml fallback)."""

    def __init__(self, html: str, prefer_selectolax: bool = True) -> None:
        self.html = html
        if prefer_selectolax and HAS_SELECTOLAX and _SelectolaxParser is not None:
            self.backend = "selectolax"
            self._tree = _SelectolaxParser(html)
            self._soup = None
        else:
            self.backend = "bs4_lxml"
            self._tree = None
            self._soup = BeautifulSoup(html, "lxml")

    def css_first(self, selector: str) -> Optional[FastNode]:
        if self.backend == "selectolax":
            node = self._tree.css_first(selector)
            return FastNode(node, "selectolax") if node is not None else None
        node = self._soup.select_one(selector)
        return FastNode(node, "bs4_lxml") if node is not None else None

    def css(self, selector: str) -> List[FastNode]:
        if self.backend == "selectolax":
            return [FastNode(n, "selectolax") for n in self._tree.css(selector)]
        return [FastNode(n, "bs4_lxml") for n in self._soup.select(selector)]

    def full_text(self, limit: int = 8000) -> str:
        if self.backend == "selectolax":
            body = self._tree.body
            raw = body.text(separator="\n", strip=True) if body else self._tree.text(separator="\n", strip=True)
            return raw[:limit]
        return self._soup.get_text("\n", strip=True)[:limit]
