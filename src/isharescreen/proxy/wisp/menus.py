"""App-scoped Wisp v2 menu trees. Keep original indices and titles for AX presses."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .protocol import Reader, message, pack, string


@dataclass(frozen=True)
class Item:
    index: int
    title: str
    enabled: bool = True
    separator: bool = False
    mark: str = ""
    key: str = ""
    mods: int = 0
    children: tuple[Item, ...] | None = None

    @property
    def identity(self):
        return self.index, self.title


def _item(reader, depth=0):
    if depth >= 16:
        raise ValueError("Menu depth exceeded")
    index, flags = reader.read("HB")
    if flags & 2:
        return Item(index, "", False, True)
    title, mark, key = reader.text(), reader.text(), reader.text()
    mods, = reader.read("B")
    children = None
    if flags & 4:
        children = tuple(_item(reader, depth + 1) for _ in range(reader.read("H")[0]))
    return Item(index, title, bool(flags & 1), False, mark, key, mods, children)


@dataclass(frozen=True)
class MenuBar:
    roots: tuple[Item, ...] = ()
    unavailable: bool = False

    def update(self, app, data):
        r = Reader(data)
        if r.text() != app:
            return self
        kind, = r.read("B")
        if kind == 0:
            count, = r.read("H")
            if count > 64:
                raise ValueError("Too many top-level menus")
            roots = tuple(Item(r.read("H")[0], r.text(), children=()) for _ in range(count))
            return MenuBar(roots)
        if kind == 1:
            node = _item(r)
            if node.children is None:
                return self
            return replace(self, roots=tuple(node if old.identity == node.identity else old
                                             for old in self.roots))
        if kind == 2:
            return MenuBar(unavailable=True)
        return self

    def allows(self, path):
        if not 2 <= len(path) <= 16:
            return False
        children = self.roots
        for step in path:
            node = next((item for item in children if item.identity == step), None)
            if not node or not node.enabled or node.separator:
                return False
            children = node.children or ()
        return node.children is None


def menu_request(app, index=0xffff):
    return message(18, string(app) + pack("H", index))


def menu_press(app, stream, path):
    body = string(app) + pack("HB", stream, len(path))
    return message(19, body + b"".join(pack("H", i) + string(title) for i, title in path))
