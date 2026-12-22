"""標準ライブラリ `html.parser` ベースの軽量ローカル DOM 抽出ユーティリティ。

正規表現による場当たり的な HTML 切り出し（例: `(.*?)</div>`）の置き換え先として、
外部依存を増やさず安全に HTML を要素木へ変換し、探索・メタ情報取得・テキスト化を行う。
テキストの正規化（NFKC 等）は行わず、呼び出し側の責務とする。
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

__all__ = [
    "DomElement",
    "parse_html",
    "iter_elements",
    "find_all",
    "find_first",
    "find_container_by_candidates",
    "element_text",
    "find_meta_content",
]

_DOCUMENT_TAG = "[document]"

_VOID_ELEMENTS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_DEFAULT_SKIP_TAGS: tuple[str, ...] = ("script", "style", "noscript", "template")

@dataclass
class DomElement:
    """HTML 要素または文書ルートを表す軽量 DOM ノード。

    Attributes:
        tag: 小文字化したタグ名。文書ルートは ``"[document]"``。
        attrs: 属性名（小文字）から属性値文字列への辞書。値なし属性は ``""``。
        children: 子要素（``DomElement``）とテキスト断片（``str``）の混在リスト。
    """

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[DomElement | str] = field(default_factory=list)


class _DomTreeBuilder(HTMLParser):
    """`html.parser.HTMLParser` を用いて耐障害性のある DOM 木を構築する内部パーサ。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = DomElement(tag=_DOCUMENT_TAG)
        self._stack: list[DomElement] = [self.root]

    @staticmethod
    def _normalize_attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for key, value in attrs:
            if not key:
                continue
            normalized.setdefault(key.lower(), "" if value is None else value)
        return normalized

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        elem = DomElement(tag=tag_lower, attrs=self._normalize_attrs(attrs))
        self._stack[-1].children.append(elem)
        if tag_lower not in _VOID_ELEMENTS:
            self._stack.append(elem)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        elem = DomElement(tag=tag_lower, attrs=self._normalize_attrs(attrs))
        self._stack[-1].children.append(elem)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in _VOID_ELEMENTS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag_lower:
                del self._stack[idx:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def parse_html(html: str) -> DomElement | None:
    """HTML 文字列を解析して文書ルート ``DomElement("[document]")`` を返す。

    空文字列・空白のみ・``None`` 相当の入力では ``None`` を返す。
    void 要素は子を持たずに処理し、閉じタグの不一致は一致する開きタグまで
    巻き戻して耐える。解析中に予期しない例外が発生しても外部へ送出しない。
    """
    if not isinstance(html, str) or not html.strip():
        return None

    builder = _DomTreeBuilder()
    try:
        builder.feed(html)
        builder.close()
    except Exception:
        return builder.root if builder.root.children else None
    return builder.root


def iter_elements(root: DomElement, *, tag: str | None = None) -> Iterator[DomElement]:
    """``root`` 配下の全要素を文書順（深さ優先先行順）にたどる。

    ``tag`` を指定した場合は小文字一致する要素のみを列挙する。
    """
    target_tag = tag.lower() if tag is not None else None
    stack: list[DomElement] = [
        child for child in reversed(root.children) if isinstance(child, DomElement)
    ]
    while stack:
        elem = stack.pop()
        if target_tag is None or elem.tag == target_tag:
            yield elem
        for child in reversed(elem.children):
            if isinstance(child, DomElement):
                stack.append(child)


def _iter_matching(
    root: DomElement,
    *,
    tag: str | None = None,
    id: str | None = None,
    class_any: Iterable[str] | None = None,
    attr: str | None = None,
    attr_value: str | None = None,
) -> Iterator[DomElement]:
    """指定条件をすべて満たす要素を文書順に列挙する内部ヘルパー。"""
    if attr is None and attr_value is not None:
        return

    wanted_classes: frozenset[str] | None = None
    if class_any is not None:
        if isinstance(class_any, str):
            wanted_classes = frozenset({class_any}) if class_any else frozenset()
        else:
            wanted_classes = frozenset(c for c in class_any if c)
        if not wanted_classes:
            return

    attr_key = attr.lower() if attr is not None else None

    for elem in iter_elements(root, tag=tag):
        if id is not None and elem.attrs.get("id") != id:
            continue
        if wanted_classes is not None:
            raw_class = elem.attrs.get("class", "")
            if not raw_class or wanted_classes.isdisjoint(raw_class.split()):
                continue
        if attr_key is not None:
            if attr_key not in elem.attrs:
                continue
            if attr_value is not None and elem.attrs[attr_key] != attr_value:
                continue
        yield elem


def find_all(
    root: DomElement,
    *,
    tag: str | None = None,
    id: str | None = None,
    class_any: Iterable[str] | None = None,
    attr: str | None = None,
    attr_value: str | None = None,
) -> list[DomElement]:
    """条件（AND）を満たす全要素を文書順のリストで返す。

    ``class_any`` は ``class`` 属性の空白区切りトークンと照合する（部分一致ではない）。
    ``id`` および ``attr`` / ``attr_value`` は完全一致で判定する。
    """
    return list(
        _iter_matching(
            root,
            tag=tag,
            id=id,
            class_any=class_any,
            attr=attr,
            attr_value=attr_value,
        )
    )


def find_first(
    root: DomElement,
    *,
    tag: str | None = None,
    id: str | None = None,
    class_any: Iterable[str] | None = None,
    attr: str | None = None,
    attr_value: str | None = None,
) -> DomElement | None:
    """条件（AND）を満たす文書順で最初の要素を返す。見つからない場合は ``None``。"""
    return next(
        _iter_matching(
            root,
            tag=tag,
            id=id,
            class_any=class_any,
            attr=attr,
            attr_value=attr_value,
        ),
        None,
    )


def find_container_by_candidates(
    root: DomElement,
    candidates: Iterable[str],
) -> DomElement | None:
    """``candidates`` の順に ``id`` 一致 → ``class`` トークン一致を文書順で探し最初の要素を返す。"""
    for raw_candidate in candidates:
        candidate = raw_candidate.strip()
        if not candidate:
            continue
        by_id = find_first(root, id=candidate)
        if by_id is not None:
            return by_id
        by_class = find_first(root, class_any=(candidate,))
        if by_class is not None:
            return by_class
    return None


def element_text(
    el: DomElement,
    *,
    br_as_newline: bool = True,
    skip_tags: Collection[str] = _DEFAULT_SKIP_TAGS,
) -> str:
    """要素配下の子孫テキストを連結して返す。

    ``br_as_newline`` が真のとき ``<br>`` を改行へ変換し、``skip_tags`` に含まれる
    要素の中身は除外する。行単位で前後空白を除去し、連続する空行は 1 行に圧縮する。
    NFKC などの文字正規化は行わない。
    """
    skip_set = {tag.lower() for tag in skip_tags}
    if el.tag in skip_set:
        return ""

    parts: list[str] = []
    stack: list[DomElement | str] = list(reversed(el.children))
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            parts.append(node)
        elif node.tag in skip_set:
            continue
        elif br_as_newline and node.tag == "br":
            parts.append("\n")
        else:
            stack.extend(reversed(node.children))

    raw = "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    compressed: list[str] = []
    prev_blank = False
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            if compressed and not prev_blank:
                compressed.append("")
                prev_blank = True
        else:
            compressed.append(stripped)
            prev_blank = False

    if compressed and not compressed[-1]:
        compressed.pop()

    return "\n".join(compressed)


def find_meta_content(root: DomElement, name: str) -> str | None:
    """``<meta property="name">`` または ``<meta name="name">`` の ``content`` を返す。"""
    if not name:
        return None
    target = name.strip().lower()
    if not target:
        return None

    for elem in iter_elements(root, tag="meta"):
        prop_val = elem.attrs.get("property", "").strip().lower()
        name_val = elem.attrs.get("name", "").strip().lower()
        if prop_val == target or name_val == target:
            content = elem.attrs.get("content")
            if content is not None:
                stripped = content.strip()
                if stripped:
                    return stripped
    return None
