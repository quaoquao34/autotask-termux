"""Parser and query helpers for Android uiautomator XML dumps."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass(frozen=True)
class Bounds:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return max(0, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(0, self.y2 - self.y1)

    @property
    def cx(self) -> int:
        return (self.x1 + self.x2) // 2

    @property
    def cy(self) -> int:
        return (self.y1 + self.y2) // 2

    @property
    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0


@dataclass
class UiNode:
    tag: str
    text: str = ""
    content_desc: str = ""
    resource_id: str = ""
    class_name: str = ""
    package: str = ""
    clickable: bool = False
    enabled: bool = True
    selected: bool = False
    checked: bool = False
    scrollable: bool = False
    bounds: Bounds = field(default_factory=lambda: Bounds(0, 0, 0, 0))
    parent: UiNode | None = field(default=None, repr=False)
    children: list[UiNode] = field(default_factory=list, repr=False)

    @property
    def label(self) -> str:
        return self.text or self.content_desc

    @property
    def combined_label(self) -> str:
        if self.text and self.content_desc and self.text != self.content_desc:
            return f"{self.text} | {self.content_desc}"
        return self.text or self.content_desc

    def clickable_target(self) -> UiNode:
        """Return self if clickable, otherwise nearest reasonably sized clickable ancestor."""
        cur: UiNode | None = self
        self_h = self.bounds.height if self.bounds.is_valid else 0
        while cur is not None:
            if cur is not self and cur.bounds.is_valid:
                # Never climb up into an entire page/sheet/list container
                if cur.bounds.height > 450 and cur.bounds.height > max(260, self_h * 4):
                    break
            if cur.clickable and cur.bounds.is_valid:
                return cur
            cur = cur.parent
        return self

    def subtree_texts(self) -> list[str]:
        out: list[str] = []
        for node in self.walk():
            if node.text:
                out.append(node.text.strip())
            if node.content_desc and node.content_desc != node.text:
                out.append(node.content_desc.strip())
        return [t for t in out if t]

    def walk(self) -> list[UiNode]:
        result: list[UiNode] = [self]
        for child in self.children:
            result.extend(child.walk())
        return result


def parse_bounds(raw: str) -> Bounds:
    match = _BOUNDS_RE.search(raw or "")
    if not match:
        return Bounds(0, 0, 0, 0)
    return Bounds(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
    )


def _as_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() == "true"


def parse_ui_xml(xml_text: str) -> UiNode | None:
    """Parse Android uiautomator XML output into a UiNode tree."""
    if not xml_text:
        return None
    idx = xml_text.find("<hierarchy")
    if idx < 0:
        idx = xml_text.find("<?xml")
    if idx > 0:
        xml_text = xml_text[idx:]
    try:
        elem = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return None
    return _build_node(elem, parent=None)


def _build_node(elem: ET.Element, parent: UiNode | None) -> UiNode:
    attrib = elem.attrib
    node = UiNode(
        tag=elem.tag,
        text=(attrib.get("text") or "").strip(),
        content_desc=(attrib.get("content-desc") or "").strip(),
        resource_id=(attrib.get("resource-id") or "").strip(),
        class_name=(attrib.get("class") or "").strip(),
        package=(attrib.get("package") or "").strip(),
        clickable=_as_bool(attrib.get("clickable"), False),
        enabled=_as_bool(attrib.get("enabled"), True),
        selected=_as_bool(attrib.get("selected"), False),
        checked=_as_bool(attrib.get("checked"), False),
        scrollable=_as_bool(attrib.get("scrollable"), False),
        bounds=parse_bounds(attrib.get("bounds", "")),
        parent=parent,
    )
    for child_elem in elem:
        node.children.append(_build_node(child_elem, parent=node))
    return node


def find_nodes(
    root: UiNode | None,
    predicate: Callable[[UiNode], bool],
) -> list[UiNode]:
    if root is None:
        return []
    return [n for n in root.walk() if predicate(n)]


def find_by_text(
    root: UiNode | None,
    patterns: tuple[str, ...] | list[str],
    *,
    exact: bool = False,
    only_enabled: bool = True,
    require_valid_bounds: bool = True,
) -> list[UiNode]:
    lowered = [p.lower() for p in patterns]

    def _match(node: UiNode) -> bool:
        if only_enabled and not node.enabled:
            return False
        if require_valid_bounds and not node.bounds.is_valid:
            return False
        candidates = [node.text.lower(), node.content_desc.lower()]
        for cand in candidates:
            if not cand:
                continue
            for pat in lowered:
                if exact and cand == pat:
                    return True
                if not exact and pat in cand:
                    return True
        return False

    return find_nodes(root, _match)


def find_by_resource_id(
    root: UiNode | None,
    id_substrings: tuple[str, ...] | list[str],
    *,
    only_enabled: bool = True,
) -> list[UiNode]:
    lowered = [s.lower() for s in id_substrings]

    def _match(node: UiNode) -> bool:
        if only_enabled and not node.enabled:
            return False
        if not node.bounds.is_valid or not node.resource_id:
            return False
        rid = node.resource_id.lower()
        return any(sub in rid for sub in lowered)

    return find_nodes(root, _match)


def screen_dimensions(root: UiNode | None) -> tuple[int, int]:
    """Infer screen width and height from hierarchy/root nodes."""
    if root is None:
        return (1080, 2400)
    max_x = 0
    max_y = 0
    for node in root.walk():
        if node.bounds.x2 > max_x:
            max_x = node.bounds.x2
        if node.bounds.y2 > max_y:
            max_y = node.bounds.y2
    if max_x >= 300 and max_y >= 400:
        return (max_x, max_y)
    return (1080, 2400)
