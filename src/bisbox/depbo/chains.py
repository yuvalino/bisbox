"""Linked lists, token lists and key/value pairs.

A :class:`Chains` is a doubly linked list of :class:`Chain` nodes that also
keeps an index table; the table (a Python list) is the source of truth and
the sibling links are kept in step with it.

Every list is also a normal Python sequence: ``len()``, iteration and indexing
work, and :meth:`BisTokens.tkn_list` gives the token texts as ``list[str]``.
"""

from __future__ import annotations

import enum
import sys
from typing import Iterator, Optional, Union

from .strings import FileStringW, GenString, _fspath, _ieq, to_text

__all__ = ['Chain', 'Chains', 'BisToken', 'BisTokens', 'TokenPair', 'TokenPairs', 'uLongPair',
           'TokenAdd', 'TokenSort']


class TokenAdd(enum.IntFlag):
    """Flags of :meth:`BisTokens.tkn_add`."""
    CASE_SENSITIVE = 1   # the duplicate check compares case
    LOWER = 2            # store the token in lower case
    NO_TRIM = 4          # (never set through tkn_add) keep surrounding spaces


class TokenSort(enum.IntEnum):
    """Orders of :meth:`BisTokens.tkn_sort` / :meth:`TokenPairs.tkn_sort`."""
    ASCENDING = 0        # strcmp order
    DESCENDING = 1
    LONGEST_FIRST = 2    # by length; equal lengths keep their order


class Chain:
    """A node of a :class:`Chains` list."""

    def __init__(self, other: Optional['Chain'] = None):
        self._next: Optional[Chain] = other._next if other is not None else None
        self._prev: Optional[Chain] = other._prev if other is not None else None

    def _setnext(self, node: Optional['Chain']) -> None:
        self._next = node

    def _setprev(self, node: Optional['Chain']) -> None:
        self._prev = node

    def next_sibling(self) -> Optional['Chain']:
        return self._next

    def previous_sibling(self) -> Optional['Chain']:
        return self._prev

    def first_sibling(self) -> 'Chain':
        node = self
        while node._prev is not None:
            node = node._prev
        return node

    def last_sibling(self) -> 'Chain':
        node = self
        while node._next is not None:
            node = node._next
        return node


class Chains:
    """A list of :class:`Chain` nodes."""

    def __init__(self, other: Optional['Chains'] = None):
        # a copy shares the nodes
        self._items: list = other._items if other is not None else []

    # -- Python conveniences
    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[Chain]:
        return iter(list(self._items))

    def __getitem__(self, index):
        return self._items[index]

    def _relink(self) -> None:
        prev = None
        for node in self._items:
            node._prev = prev
            node._next = None
            if prev is not None:
                prev._next = node
            prev = node

    # -- list interface
    def Clear(self) -> None:
        """Nothing to do: the nodes are kept."""

    def AddChain(self, node: Optional[Chain]) -> Optional[Chain]:
        """Append ``node``."""
        if node is None:
            return None
        self._items.append(node)
        self._relink()
        return node

    def InsertChain(self, node: Optional[Chain], after: Optional[Chain] = None) -> Optional[Chain]:
        """Insert ``node`` after ``after``, or at the head when ``after`` is ``None``."""
        if node is None:
            return None
        if after is None:
            self._items.insert(0, node)
        else:
            index = self._index_of(after)
            self._items.insert(len(self._items) if index < 0 else index + 1, node)
        self._relink()
        return node

    def _index_of(self, node: Chain) -> int:
        for i, item in enumerate(self._items):
            if item is node:
                return i
        return -1

    def GetChain(self, index: int) -> Optional[Chain]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def first(self) -> Optional[Chain]:
        return self._items[0] if self._items else None

    def last_child(self) -> Optional[Chain]:
        return self._items[-1] if self._items else None

    def get_count(self) -> int:
        return len(self._items)

    def DeleteAllChain(self) -> None:
        for node in self._items:
            node._next = node._prev = None
        del self._items[:]

    def release(self, node: Chain) -> bool:
        """Unlink ``node`` without destroying it."""
        index = self._index_of(node)
        if index < 0:
            return False
        del self._items[index]
        node._next = node._prev = None
        self._relink()
        return True

    def DeleteChain(self, node: Chain) -> bool:
        return self.release(node)

    def DeleteChainRetNext(self, node: Chain) -> Optional[Chain]:
        """Delete ``node`` and return the one that followed it."""
        index = self._index_of(node)
        if index < 0:
            return None
        following = self._items[index + 1] if index + 1 < len(self._items) else None
        self.release(node)
        return following


class BisToken(Chain):
    """One token of a :class:`BisTokens` list: a :class:`Chain` carrying a name."""

    def __init__(self, name: Optional[str] = None, flags: int = 0):
        super().__init__()
        self._name = GenString()
        self._name.str_dup(name, not flags & TokenAdd.NO_TRIM)
        if flags & TokenAdd.LOWER:
            self._name.str_ToLower()

    @property
    def name(self) -> str:
        return self._name.Get()

    @name.setter
    def name(self, value: str) -> None:
        self._name.str_dup(value, False)

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return '%s(%r)' % (type(self).__name__, self.name)


#: extensions that ``tkn_convert_csv`` turns into ``.ext`` when given bare
_BARE_EXTENSIONS = ('wss', 'ogg', 'jpg', 'wav', 'fsm', 'paa', 'pac')


class BisTokens(Chains):
    """A list of unique strings, typically file filters such as ``*.paa``."""

    # -- Python conveniences
    def tkn_list(self) -> list:
        """The token texts as a list."""
        return [t.name for t in self._items]

    def __contains__(self, name) -> bool:
        return self.tkn_find(str(name), 0) is not None

    def __repr__(self) -> str:
        return '%s(%r)' % (type(self).__name__, self.tkn_list())

    # -- thin wrappers
    def GetFirst(self) -> Optional[BisToken]:
        return self.first()

    def Empty(self) -> None:
        self.DeleteAllChain()

    def Clear(self) -> None:
        self.DeleteAllChain()

    def IsEmpty(self) -> bool:
        return not self._items

    def get_table(self, count=None) -> list:
        """The tokens as a list (``count`` is not used)."""
        return list(self._items)

    # -- tokens
    def tkn_find(self, name: Optional[str], case_sensitive: int = 0) -> Optional[BisToken]:
        for token in self._items:
            if token._name.Compare(name, bool(case_sensitive)):
                return token
        return None

    def tkn_find_index(self, name: Optional[str], case_sensitive: int = 0) -> int:
        for i, token in enumerate(self._items):
            if token._name.Compare(name, bool(case_sensitive)):
                return i
        return -1

    def tkn_add(self, name: Union[str, 'BisTokens', None], flags: int = 0) -> int:
        """Add a token unless already there.  Returns 1 when added, 0 for a duplicate.

        ``flags``: see :class:`TokenAdd`.  Given another ``BisTokens``, all its
        tokens are appended (no duplicate check) and ``None`` is
        returned.
        """
        if isinstance(name, Chains):
            for token in list(name._items):
                self.AddChain(BisToken(token.name, 0))
            return None
        name = _fspath(name)
        if self.tkn_find(name, flags & TokenAdd.CASE_SENSITIVE) is not None:
            return 0
        self.AddChain(BisToken(name, flags & TokenAdd.LOWER))
        return 1

    def tkn_make_lower(self) -> None:
        for token in self._items:
            token._name.str_ToLower()

    def tkn_convert_cat(self, text) -> Optional[BisToken]:
        """Replace the list with the items of a NUL separated ("concatenated") string.

        A Python list of strings is accepted too.  Returns the first token.
        """
        self.DeleteAllChain()
        if text is None:
            return None
        parts = text if isinstance(text, (list, tuple)) else str(text).split('\0')
        for part in parts:
            if not part:
                break
            self.tkn_add(part.strip(), 0)
        return self.first()

    def tkn_convert_csv(self, text: Optional[str]) -> Optional[BisToken]:
        """Replace the list with the items of ``"a, b, c"``.

        When ``text`` names an existing file, the list is read from that file.
        Bare ``wss ogg jpg wav fsm paa pac`` become ``.wss`` etc.
        """
        self.DeleteAllChain()
        text = _fspath(text)
        if not text:
            return None
        fs = FileStringW()
        if fs.fs_Exists(1, text):
            text = fs.fs_ReadTextFile(text)
            if text is None:
                return None
        return self.tkn_common_convert(text)

    def tkn_common_convert(self, text: str) -> Optional[BisToken]:
        for part in to_text(text).split(','):
            self.tkn_add(part.strip(), 0)
        for token in self._items:
            for ext in _BARE_EXTENSIONS:
                if token._name.Compare(ext, False):
                    token._name.Format('.%s', ext)
                    break
        return self.first()

    # -- sorting
    def _sort(self, start: Optional[BisToken], order: int) -> Optional[BisToken]:
        """Pick the token that goes next for ``order`` among ``start`` and its followers."""
        if start is None:
            return None
        masked = order & 6
        if masked in (2, 4):
            self._sort(start, 1)
            self._sort(start, 0)
        elif masked == 6:
            return None
        best = start
        if order == 0:
            node = start._next
            while node is not None:
                if _c_bytes(best.name) > _c_bytes(node.name):
                    best = node
                node = node._next
        elif order == 1:
            node = start._next
            while node is not None:
                if _c_bytes(best.name) < _c_bytes(node.name):
                    best = node
                node = node._next
        elif order == 2:
            longest = 0
            node = start
            while node is not None:
                n = len(_c_bytes(node.name))
                if n > longest:
                    longest, best = n, node
                node = node._next
        else:
            return None
        return best

    def tkn_sort(self, order: int = 0) -> None:
        """Sort in place; see :class:`TokenSort`.  Duplicates (ignoring case) are dropped."""
        if not self._items:
            return
        ordered = BisTokens()
        while self._items:
            pick = self._sort(self._items[0], order)
            if pick is None:
                break
            ordered.tkn_add(pick.name, 0)
            self.DeleteChain(pick)
        self.tkn_add(ordered)


def _c_bytes(text: str) -> bytes:
    """What ``strcmp`` compares."""
    return text.encode('utf-8', 'surrogateescape')


class TokenPair(BisToken):
    """A name with a value."""

    def __init__(self, name: Optional[str] = None, value: Optional[str] = None):
        super().__init__(name, 0)
        self._value = GenString()
        self._value.str_dup(value, True)

    @property
    def value(self) -> str:
        return self._value.Get()

    @value.setter
    def value(self, text: str) -> None:
        self._value.str_dup(text, False)

    def __repr__(self) -> str:
        return 'TokenPair(%r, %r)' % (self.name, self.value)


class TokenPairs(BisTokens):
    """A list of unique ``name = value`` pairs (names compare case-insensitively)."""

    def tkn_list(self) -> list:
        """``(name, value)`` tuples."""
        return [(t.name, t.value) for t in self._items]

    def tkn_dict(self) -> dict:
        """``{name: value}``."""
        return {t.name: t.value for t in self._items}

    def tkn_find(self, name: Optional[str], case_sensitive: int = 0) -> Optional[TokenPair]:
        return super().tkn_find(name, case_sensitive)

    def tkn_find_value(self, name: Optional[str], case_sensitive: int = 0) -> Optional[str]:
        pair = self.tkn_find(name, case_sensitive)
        return None if pair is None else pair.value

    def tkn_add(self, name, value: Optional[str] = None) -> Optional[TokenPair]:
        """Add a pair; ``None`` when the name is already there.

        Also takes a :class:`TokenPair` (copied) or a whole :class:`TokenPairs`.
        """
        if isinstance(name, Chains):
            for pair in list(name._items):
                self.tkn_add(pair)
            return None
        if isinstance(name, TokenPair):
            name, value = name.name, name.value
        name = _fspath(name)
        if self.tkn_find(name, 0) is not None:
            return None
        return self.AddChain(TokenPair(name, _fspath(value)))

    def tkn_replace(self, name: str, value: Optional[str]) -> TokenPair:
        """Set the value of ``name``, adding the pair when it is new."""
        pair = self.tkn_find(name, 0)
        if pair is None:
            return self.tkn_add(name, value)
        pair._value.str_dup(value, False)
        return pair

    def tkn_add_token_equals(self, line: Optional[str]) -> int:
        """Parse ``name = value`` (either side may be double quoted) and add it.

        Returns 1 when added or harmless (empty line, ``#`` comment, same value
        again), 0 when the line cannot be parsed or would change an existing
        value (reported on stderr), -1 when the value is missing.
        """
        if line is None:
            return 0
        text = line.replace('\t', ' ').strip(' ')
        if not text or text[0] == '#':
            return 1
        has_equals = False
        if text[0] == '"':
            close = text.find('"', 1)
            if close < 0:
                return 0
            name = text[1:close]
            if not name:
                return 0
            rest = text[close + 1:].lstrip(' ')
            if rest.startswith('='):
                has_equals = True
                rest = rest[1:].lstrip(' ')
        else:
            i = 1
            while i < len(text) and text[i] not in ' =':
                i += 1
            if i >= len(text):
                return 0
            name = text[:i]
            rest = text[i:].lstrip(' ')
            if rest.startswith('='):
                has_equals = True
                rest = rest[1:].lstrip(' ')
        if not rest:
            return -1
        value = rest
        if value[0] == '"':
            close = value.find('"', 1)
            if close < 0:
                return 0
            if close == 1 or value[close + 1:]:
                return 0
            value = value[1:close]
        if has_equals and value.endswith(';'):
            value = value[:-1]
            if not value:
                return 0
        if self.tkn_add(name, value) is not None:
            return 1
        existing = self.tkn_find_value(name, 0)
        if _ieq(existing or '', value):
            return 1
        sys.stderr.write("attempt to change tokenlist '%s' value\n" % name)
        sys.stderr.write("from: '%s'\n" % existing)
        sys.stderr.write("to: '%s'\n" % value)
        return 0

    def tkn_sort(self, order: int = 0) -> None:
        """Sort by name; see :class:`TokenSort`."""
        if not self._items:
            return
        ordered = TokenPairs()
        while self._items:
            pick = self._sort(self._items[0], order)
            if pick is None:
                break
            ordered.tkn_add(pick)
            self.DeleteChain(pick)
        self.tkn_add(ordered)


class uLongPair:
    """Two unsigned 32 bit numbers (``first``, ``second``) that are operated on together."""

    __slots__ = ('first', 'second')

    _MASK = 0xFFFFFFFF

    def __init__(self, first: int = 0, second: Optional[int] = None):
        """``uLongPair(n)`` sets both to ``n``; ``uLongPair(a, b)`` sets each."""
        if isinstance(first, uLongPair):
            first, second = first.first, first.second
        elif second is None:
            second = first
        self.first = first & self._MASK
        self.second = second & self._MASK

    def _apply(self, other, op) -> 'uLongPair':
        if isinstance(other, uLongPair):
            a, b = other.first, other.second
        else:
            a = b = int(other)
        self.first = op(self.first, a) & self._MASK
        self.second = op(self.second, b) & self._MASK
        return self

    def __iadd__(self, other):
        return self._apply(other, lambda x, y: x + y)

    def __isub__(self, other):
        return self._apply(other, lambda x, y: x - y)

    def __imul__(self, other):
        return self._apply(other, lambda x, y: x * y)

    def __itruediv__(self, other):
        return self._apply(other, lambda x, y: x // (y & self._MASK))

    __ifloordiv__ = __itruediv__

    def __irshift__(self, other):
        return self._apply(other, lambda x, y: x >> (y & 31))

    def __ilshift__(self, other):
        return self._apply(other, lambda x, y: x << (y & 31))

    def __eq__(self, other) -> bool:
        if isinstance(other, uLongPair):
            return (self.first, self.second) == (other.first, other.second)
        if isinstance(other, tuple):
            return (self.first, self.second) == other
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.first, self.second))

    def __iter__(self):
        return iter((self.first, self.second))

    def __repr__(self) -> str:
        return 'uLongPair(%d, %d)' % (self.first, self.second)
