# Copyright © 2019 Clément Pit-Claudel
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from typing import Dict, Any, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from typing_extensions import Self
    from .core import Driver, Fragment

import json
import pickle
import re
from copy import deepcopy
from functools import wraps
from importlib import import_module
from os import path, makedirs, unlink
from pathlib import Path

from . import core, tokens
from .core import _Path

COMMENTS_RE = re.compile(r"^\s*//.*$", re.MULTILINE)
def uncomment(s):
    return COMMENTS_RE.sub("", s)

def loads(s, **kwargs):
    """Load a JSON document from string `s`, ignoring // comments."""
    return json.loads(uncomment(s), **kwargs)

TYPE_OF_ALIASES = {
    "text": core.Text,
    "hypothesis": core.Hypothesis,
    "goal": core.Goal,
    "message": core.Message,
    "sentence": core.Sentence,
    "goals": core.Goals,
    "messages": core.Messages,
    "tstr": tokens.TokenizedStr
}

ALIASES_OF_TYPE = {
    cls.__name__: alias for (alias, cls) in TYPE_OF_ALIASES.items()
}

TYPES = tuple(TYPE_OF_ALIASES.values())

class CacheState:
    def __init__(self, persistent: Optional[Dict[str, Dict[str, Any]]]=None):
        self.persistent: Dict[str, Dict[str, Any]] = persistent or {}
        self.ephemeral: Dict[str, Dict[str, Any]] = {}

    def specialize(self, key: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        return (self.persistent.setdefault(key, {}),
                self.ephemeral.setdefault(key, {}))

class PlainSerializer:
    """Convert arrays and dictionaries of namedtuples to and from JSON.

    Plain roundtrip:
    >>> from .core import Text as T
    >>> obj = {'a': [[1, T('A')], [1, T('A')], {'c': 3}], 'b': {'c': 3}}
    >>> enc = PlainSerializer.encode(obj, CacheState()); enc
    {'a': [[1, {'_type': 'text', 'contents': 'A'}],
           [1, {'_type': 'text', 'contents': 'A'}],
           {'c': 3}], 'b': {'c': 3}}
    >>> dec = PlainSerializer.decode(enc, CacheState()); dec
    {'a': [[1, Text(contents='A')], [1, Text(contents='A')], {'c': 3}], 'b': {'c': 3}}
    >>> PlainSerializer.encode(dec, CacheState()) == enc
    True

    TokenStr roundtrip:
    >>> from .tokens import TokenizedStr, Token, Tokens
    >>> toks = [Token(slice(0, 5), ("keyword",))]
    >>> ts = TokenizedStr("hello", Tokens(toks, slice(0, 1), slice(0, 5)),
    ...                   {("keyword",): "Keyword"})
    >>> memo = CacheState()
    >>> enc = PlainSerializer.encode({"s": ts}, memo)
    >>> dec = PlainSerializer.decode(enc, CacheState(memo.persistent))
    >>> str(dec["s"]) == "hello"
    True

    Type map reuse in tokens.py:
    >>> dmemo = CacheState(memo.persistent)
    >>> d1 = PlainSerializer.decode(enc, dmemo)
    >>> d2 = PlainSerializer.decode(enc, dmemo)
    >>> d1["s"].type_map is d2["s"].type_map
    True
    """
    @staticmethod
    def encode(obj: Any, memo: Optional[CacheState]=None) -> Any:
        memo = memo or CacheState()
        if isinstance(obj, list):
            return [PlainSerializer.encode(x, memo) for x in obj]
        if isinstance(obj, dict):
            assert "_type" not in obj
            return {k: PlainSerializer.encode(v, memo) for k, v in obj.items()}
        type_name = ALIASES_OF_TYPE.get(type(obj).__name__)
        if type_name:
            d: Dict[str, Any] = {"_type": type_name} # Put _type first
            if hasattr(obj, "js_encode"):
                obj.js_encode(PlainSerializer, d, *memo.specialize(type_name))
            elif hasattr(obj, "_asdict"):
                for k, v in obj._asdict().items():
                    d[k] = PlainSerializer.encode(v, memo)
            return d
        assert obj is None or isinstance(obj, (int, str))
        return obj

    @staticmethod
    def decode(js, memo: Optional[CacheState]=None):
        memo = memo or CacheState()
        if isinstance(js, list):
            return [PlainSerializer.decode(x, memo) for x in js]
        if isinstance(js, dict):
            obj = {k: PlainSerializer.decode(v, memo) for k, v in js.items()}
            type_name = obj.pop("_type", None) # Avoid mutating `js`
            if type_name:
                typ = TYPE_OF_ALIASES[type_name]
                if hasattr(typ, "js_decode"):
                    return typ.js_decode(PlainSerializer, obj, # type: ignore
                                         *memo.specialize(type_name))
                return typ(**obj)
            return obj
        return js

class DeduplicatingSerializer:
    """Like ``PlainSerializer``, but deduplicate references to objects in ``TYPES``.
    Specifically, deduplication works by replacing repeated objects with a
    special dictionary ``{"*": N}``, where ``N`` is an index into the list of
    all objects encoded up to that point.

    >>> from .core import Text as T
    >>> obj = {'a': [[1, T('A')], [1, T('A')], {'c': 3}], 'b': {'c': 3}}
    >>> enc = DeduplicatingSerializer.encode(obj); enc
    {'a': [[1, {'&': 'text', '_': ['A']}], [1, {'*': 0}], {'c': 3}], 'b': {'c': 3}}
    >>> dec = DeduplicatingSerializer.decode(enc); dec
    {'a': [[1, Text(contents='A')], [1, Text(contents='A')], {'c': 3}], 'b': {'c': 3}}
    """
    @staticmethod
    def encode(obj):
        obj_table = {}
        def encode(obj):
            if isinstance(obj, list):
                return [encode(x) for x in obj]
            if isinstance(obj, dict):
                assert "*" not in obj and "&" not in obj
                return {k: encode(v) for k, v in sorted(obj.items())}
            type_name = ALIASES_OF_TYPE.get(type(obj).__name__)
            if type_name:
                key = pickle.dumps(obj)
                if key in obj_table:
                    return {"*": obj_table[key]}
                d = {"&": type_name, "_": [encode(v) for v in obj._asdict().values()]}
                obj_table[key] = len(obj_table)
                return d
            assert obj is None or isinstance(obj, (int, str))
            return obj
        return encode(obj)

    @staticmethod
    def decode(js, copy=False):
        obj_table = []
        def decode(js):
            if isinstance(js, list):
                return [decode(x) for x in js]
            if isinstance(js, dict):
                if "*" in js: # Pointer
                    obj = obj_table[js["*"]]
                    return deepcopy(obj) if copy else obj
                if "&" in js: # Reference
                    obj = TYPE_OF_ALIASES[js["&"]](*(decode(v) for v in js["_"]))
                    obj_table.append(obj)
                    return obj
                return {k: decode(v) for k, v in sorted(js.items())}
            return js
        return decode(js)

class FullyDeduplicatingSerializer:
    """Like ``DeduplicatingSerializer``, but also deduplicate basic types.

    >>> from .core import Text as T
    >>> obj = {'a': [[1, T('A')], [1, T('A')], {'c': 3}], 'b': {'c': 3}}
    >>> enc = FullyDeduplicatingSerializer.encode(obj); enc
    {'a': [[1, {'&': 'text', '_': ['A']}], {'*': 3}, {'c': 3}], 'b': {'*': 5}}
    >>> dec = FullyDeduplicatingSerializer.decode(enc); dec
    {'a': [[1, Text(contents='A')], [1, Text(contents='A')], {'c': 3}], 'b': {'c': 3}}
    """
    @staticmethod
    def encode(obj):
        obj_table = {}
        def encode(obj):
            key = pickle.dumps(obj)
            ref = obj_table.get(key)
            if ref is not None:
                return {"*": ref}
            val = _encode(obj)
            obj_table[key] = len(obj_table)
            return val
        def _encode(obj):
            if isinstance(obj, list):
                return [encode(x) for x in obj]
            if isinstance(obj, dict):
                assert "*" not in obj and "&" not in obj
                return {k: encode(v) for k, v in sorted(obj.items())}
            type_name = ALIASES_OF_TYPE.get(type(obj).__name__)
            if type_name:
                return {"&": type_name, "_": [encode(v) for v in obj._asdict().values()]}
            assert obj is None or isinstance(obj, (int, str))
            return obj
        return encode(obj)

    @staticmethod
    def decode(js, copy=False):
        obj_table = []
        def decode(js):
            if isinstance(js, dict) and "*" in js:
                obj = obj_table[js["*"]]
                return deepcopy(obj) if copy else obj
            obj = _decode(js)
            obj_table.append(obj)
            return obj
        def _decode(js):
            if isinstance(js, list):
                return [decode(x) for x in js]
            if isinstance(js, dict):
                if "&" in js:
                    return TYPE_OF_ALIASES[js["&"]](*(decode(v) for v in js["_"]))
                return {k: decode(v) for k, v in sorted(js.items())}
            return js
        return decode(js)

class GoalStore:
    """A budget-limited, hypothesis-deduplicating store for proof goals.

    Documents with hundreds of short subgoals tend to repeat the same
    hypotheses over and over, which inflates JSON caches.  ``GoalStore``
    interns hypotheses in a shared table and lets each goal refer to them by
    index, so repeated hypotheses are stored once.  Hypotheses are keyed by
    their full contents (names, body, and type), so two goals that project to
    the same text but bind different values in local definitions (say, ``m :=
    0`` vs. ``m := 1``) are *not* merged: replaying the store keeps them
    apart.

    ``budget`` caps the number of distinct hypothesis records retained
    (``None`` means unlimited, which preserves all goals).  A goal whose
    hypotheses would exceed the budget is recorded with ``hyps: null`` and its
    index is appended to ``dropped``, so it is always explicit which records
    were not fully preserved.

    The encoded form is a plain JSON dictionary.  ``decode_goal`` and
    ``decode_hypotheses_of`` read a single goal straight from that dictionary
    without unpacking the rest of the history.

    >>> from .core import Hypothesis as H, Goal as G
    >>> h0, h1 = H(["m"], "0", "nat"), H(["m"], "1", "nat")
    >>> g0, g1 = G(None, "m = 0", [h0]), G(None, "m = 0", [h1])

    Goals whose hypotheses differ only in local definition values stay apart:
    >>> store = GoalStore()
    >>> store.add_goal(g0, source=0), store.add_goal(g1, source=0)
    (True, True)
    >>> store.add_goal(g0, source=1) # Truly identical state: shares records
    True
    >>> js = store.encode()
    >>> js["hypotheses"]
    [{'names': ['m'], 'body': '0', 'type': 'nat'},
     {'names': ['m'], 'body': '1', 'type': 'nat'}]
    >>> [g["hyps"] for g in js["goals"]]
    [[0], [1], [0]]

    When the retention budget is exhausted, dropped records are explicit:
    >>> limited = GoalStore(budget=1)
    >>> limited.add_goal(g0), limited.add_goal(g1), limited.add_goal(g0)
    (True, False, True)
    >>> limited.dropped
    [1]
    >>> limited.encode()["goals"][1]
    {'name': None, 'conclusion': 'm = 0', 'hyps': None, 'source': None}

    Single goals decode without unpacking the whole store:
    >>> GoalStore.decode_goal(js, 1)
    Goal(name=None, conclusion='m = 0', hypotheses=[Hypothesis(names=['m'], body='1', type='nat')])
    >>> GoalStore.decode_goal(limited.encode(), 1) is None # Dropped
    True

    Full roundtrip:
    >>> GoalStore.decode(js).goals == [g0, g1, g0]
    True
    """

    TYPE = "goalstore"
    VERSION = 1

    def __init__(self, budget: Optional[int] = None):
        self.budget = budget
        self.hypotheses: List[core.Hypothesis] = []
        self._hyp_ids: Dict[Tuple[Tuple[str, ...], Optional[str], str], int] = {}
        self.goals: List[Optional[core.Goal]] = []
        self.sources: List[Optional[int]] = []
        self.dropped: List[int] = []

    @staticmethod
    def _hyp_key(hyp: core.Hypothesis) -> Tuple[Tuple[str, ...], Optional[str], str]:
        # The body is part of the key: local definitions with the same name
        # but different values must not be merged.
        return (tuple(hyp.names), hyp.body, hyp.type)

    def _intern(self, hyp: core.Hypothesis) -> int:
        key = self._hyp_key(hyp)
        idx = self._hyp_ids.get(key)
        if idx is None:
            idx = len(self.hypotheses)
            self.hypotheses.append(hyp)
            self._hyp_ids[key] = idx
        return idx

    def add_goal(self, goal: core.Goal, source: Optional[int] = None) -> bool:
        """Add `goal` to this store; return ``False`` if it was dropped.

        A goal is dropped (recorded with ``hyps: null``) when interning its
        hypotheses would exceed this store's budget.  Dropping is atomic per
        goal: either all of its hypotheses are preserved, or none are.  The
        name and conclusion of a dropped goal are still recorded, so it is
        always possible to tell which records were not fully preserved.
        """
        fresh = {self._hyp_key(h) for h in goal.hypotheses} - self._hyp_ids.keys()
        if self.budget is not None and len(self.hypotheses) + len(fresh) > self.budget:
            self.dropped.append(len(self.goals))
            self.goals.append(goal)
            self.sources.append(source)
            return False
        for hyp in goal.hypotheses:
            self._intern(hyp)
        self.goals.append(goal)
        self.sources.append(source)
        return True

    @classmethod
    def from_annotated(cls, annotated: "List[List[core.Fragment]]",
                       budget: Optional[int] = None) -> "GoalStore":
        """Collect the goals of an annotated document into a new store.

        Each goal is tagged with the ordinal of its sentence in the document,
        so saved results can be traced back to the branch that produced them.
        """
        store = cls(budget)
        source = 0
        for fragments in annotated:
            for fr in fragments:
                if isinstance(fr, core.Sentence):
                    for goal in fr.goals:
                        store.add_goal(goal, source)
                    source += 1
        return store

    def hypotheses_of(self, idx: int) -> List[core.Hypothesis]:
        """Return the hypotheses of goal `idx` (all premises of that branch)."""
        goal = self.goals[idx]
        if goal is None or idx in self.dropped:
            raise KeyError("Goal {} was dropped (retention budget exhausted)".format(idx))
        return list(goal.hypotheses)

    def encode(self) -> Dict[str, Any]:
        """Encode this store as a plain JSON dictionary."""
        dropped = set(self.dropped)
        def encode_goal(idx, goal, source):
            if goal is None or idx in dropped:
                name = conclusion = None
                if goal is not None:
                    name, conclusion = goal.name, goal.conclusion
                return {"name": name, "conclusion": conclusion,
                        "hyps": None, "source": source}
            return {"name": goal.name,
                    "conclusion": goal.conclusion,
                    "hyps": [self._hyp_ids[self._hyp_key(h)] for h in goal.hypotheses],
                    "source": source}
        return {"_type": self.TYPE,
                "version": self.VERSION,
                "budget": self.budget,
                "hypotheses": [{"names": list(h.names), "body": h.body, "type": h.type}
                               for h in self.hypotheses],
                "goals": [encode_goal(i, g, s)
                          for i, (g, s) in enumerate(zip(self.goals, self.sources))],
                "dropped": list(self.dropped)}

    @classmethod
    def _check_header(cls, js: Dict[str, Any]) -> None:
        if js.get("_type") != cls.TYPE:
            raise ValueError("Not a GoalStore document: {!r}".format(js.get("_type")))
        if js.get("version") != cls.VERSION:
            raise ValueError("Unsupported GoalStore version: {!r}".format(js.get("version")))

    @staticmethod
    def _decode_hyp(js: Dict[str, Any]) -> core.Hypothesis:
        return core.Hypothesis(list(js["names"]), js["body"], js["type"])

    @classmethod
    def decode_goal(cls, js: Dict[str, Any], idx: int) -> Optional[core.Goal]:
        """Decode goal `idx` of an encoded store, or ``None`` if it was dropped.

        Only that goal's record and the hypotheses it refers to are unpacked;
        the rest of the history is left untouched.
        """
        cls._check_header(js)
        g = js["goals"][idx]
        if g["hyps"] is None:
            return None
        hyps = [cls._decode_hyp(js["hypotheses"][h]) for h in g["hyps"]]
        return core.Goal(g["name"], g["conclusion"], hyps)

    @classmethod
    def decode_hypotheses_of(cls, js: Dict[str, Any], idx: int) -> Optional[List[core.Hypothesis]]:
        """Decode just the hypotheses of goal `idx` (``None`` if dropped)."""
        goal = cls.decode_goal(js, idx)
        return None if goal is None else list(goal.hypotheses)

    @classmethod
    def decode(cls, js: Dict[str, Any]) -> "GoalStore":
        """Decode an encoded store in full."""
        cls._check_header(js)
        store = cls(js.get("budget"))
        store.hypotheses = [cls._decode_hyp(h) for h in js["hypotheses"]]
        store._hyp_ids = {cls._hyp_key(h): i for i, h in enumerate(store.hypotheses)}
        for g in js["goals"]:
            if g["hyps"] is None:
                store.goals.append(None)
            else:
                hyps = [store.hypotheses[h] for h in g["hyps"]]
                store.goals.append(core.Goal(g["name"], g["conclusion"], hyps))
            store.sources.append(g.get("source"))
        store.dropped = list(js["dropped"])
        return store

    @staticmethod
    def coq_context(goal: core.Goal) -> str:
        """Render `goal` as a Coq term binding its hypotheses before its conclusion.

        Hypotheses with a body become ``let`` bindings (local definitions);
        the others become ``forall`` binders.  The result is a self-contained
        term that Coq can consume to recheck candidates against this branch's
        own premises.

        >>> from .core import Hypothesis as H, Goal as G
        >>> GoalStore.coq_context(G(None, "m = 0", [H(["b"], None, "bool"), H(["m"], "0", "nat")]))
        'forall (b : bool), let m := 0 in m = 0'
        """
        term = goal.conclusion
        for hyp in reversed(goal.hypotheses):
            if hyp.body is None:
                term = "forall ({} : {}), {}".format(" ".join(hyp.names), hyp.type, term)
            else:
                term = "let {} := {} in {}".format(hyp.names[0], hyp.body, term)
        return term

def deprecated(fn, old_name):
    @wraps(fn)
    def _fn(*args, **kwargs):
        import warnings
        MSG = "Function {} deprecated; use {} instead."
        warnings.warn(MSG.format(old_name, fn.__name__),
                      category=DeprecationWarning, stacklevel=2)
        return fn(*args, **kwargs)
    return _fn

json_of_annotated = deprecated(PlainSerializer.encode, "json_of_annotated")
annotated_of_json = deprecated(PlainSerializer.decode, "annotated_of_json")

def validate_metadata(metadata, reference, cache_file):
    if metadata != reference:
        MSG = "Outdated metadata in {} ({} != {})"
        print(MSG.format(cache_file, metadata, reference))
        return False
    return True

def validate_data(data, reference, cache_file):
    if data != reference:
        MSG = "Outdated contents in {}: recomputing"
        print(MSG.format(cache_file))
        return False
    return True

class Cache:
    def __init__(self, data, cache_file):
        self.data = data
        self.cache_file = cache_file
        self.serializer = PlainSerializer

    @staticmethod
    def normalize(obj: Any) -> Any:
        if isinstance(obj, (list, tuple)):
            return [Cache.normalize(o) for o in obj]
        if isinstance(obj, dict):
            return {k: Cache.normalize(v) for (k, v) in obj.items()}
        return obj

    def _validate(self, chunks, metadata):
        # Note that we validate "metadata" but not "driver".  This is to prevent
        # Coq upgrades from invalidating caches.  It's easy to force invalidation
        # by hand (delete the caches), whereas automatic invalidation on Coq
        # upgrades would make it a pain to keep a collection of examples (say, a
        # blog) with dependencies on different libraries and Coq versions.
        return (self.data is not None
           and validate_metadata(self.data["metadata"], metadata, self.cache_file)
           and validate_data(self.data.get("chunks"), chunks, self.cache_file))

    def get(self, chunks, metadata):
        if not self._validate(self.normalize(chunks), self.normalize(metadata)):
            return None
        return self.serializer.decode(self.data.get("annotated"),
                                      CacheState(self.data.get("memo", {})))

    @property
    def driver_info(self):
        return core.DriverInfo(*self.data.get("driver", ("Coq+SerAPI", "??")))

    def put(self, chunks, metadata, annotated, driver):
        memo = CacheState()
        annotated = self.serializer.encode(annotated, memo)
        memo_dict = { "memo": memo.persistent } if memo.persistent else {}
        self.data = {"driver": self.normalize(driver),
                     "metadata": self.normalize(metadata),
                     "chunks": list(chunks),
                     "annotated": annotated,
                     **memo_dict}

    def update(self, chunks: "List[str]", driver: "Driver") -> "List[List[Fragment]]":
        annotated = self.get(chunks, driver.metadata)
        if annotated is None:
            annotated = driver.annotate(chunks)
            self.put(chunks, driver.metadata, annotated, driver.version_info())
        return annotated

class BaseCacheSet:
    def __enter__(self) -> "Self":
        raise NotImplementedError()
    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        raise NotImplementedError()
    def __getitem__(self, lang) -> Cache:
        raise NotImplementedError()

class TrivialCacheSet(BaseCacheSet):
    def __init__(self, *_args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def __getitem__(self, lang):
        return Cache(None, None)

class FileCacheSet(BaseCacheSet):
    CACHE_VERSION = "2"

    LANG_PREFIX = "&"
    METADATA = {"cache_version": CACHE_VERSION}

    KNOWN_COMPRESSIONS = {
        "none": ("builtins", ""),
        "gzip": ("gzip", ".gz"),
        "xz": ("lzma", ".xz"),
    }

    def __init__(self, cache_root: _Path, doc_path: _Path, cache_compression):
        self.cache_root = path.realpath(Path(cache_root))
        self.wanted_compression = cache_compression or "none"
        if self.wanted_compression not in self.KNOWN_COMPRESSIONS:
            raise ValueError("Unsupported cache compression: {}".format(cache_compression))

        doc_path = path.realpath(Path(doc_path))
        doc_root = path.commonpath((self.cache_root, doc_path))
        self.cache_rel_file = path.relpath(doc_path, doc_root) + ".cache"
        self.cache_file = path.join(cache_root, self.cache_rel_file)
        self.cache_dir = path.dirname(self.cache_file)
        makedirs(self.cache_dir, exist_ok=True)

        self.ondisk_compression, self.js = self._read()
        self.caches = self._read_caches() if self._validate() else {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self._write()
        return False

    @classmethod
    def _upgrade(cls, contents):
        """Upgrade old cache contents to the latest cache version.

        (Breaking compatibility with old caches is undesirable, because such
        caches may have been created with old versions of Coq or old source code
        and may not be easy to rebuild, so we prefer to have an upgrade path).
        """
        metadata = contents.get("metadata", {})
        version = metadata.get("cache_version")
        if version == "1":
            metadata.pop("cache_version", None)
            if "generator" in contents:
                # 2ce6c0a4741084b7e437c5aea0fc1e73cf7a354d
                contents["driver"] = contents.pop("generator")
            # d376077b1bc98f431b990b3371201b415ed5733a
            return {"metadata": cls.METADATA,
                    **{cls.LANG_PREFIX + "coq":
                       {"metadata": contents.pop("metadata"),
                        **contents}}}
        return contents

    def _read_caches(self):
        assert self.js is not None
        return {key[len(self.LANG_PREFIX):]: Cache(data, self.cache_rel_file)
                for key, data in sorted(self.js.items())
                if key.startswith(self.LANG_PREFIX)}

    def _open(self, compression, mode):
        mod, ext = self.KNOWN_COMPRESSIONS[compression]
        return import_module(mod).open(self.cache_file + ext, mode=mode) # type: ignore

    def _read(self):
        for compression in self.KNOWN_COMPRESSIONS:
            try:
                with self._open(compression, mode="rt") as cache:
                    return compression, self._upgrade(loads(cache.read()))
            except FileNotFoundError:
                pass
        return None, None

    def _validate(self):
        return self.js and validate_metadata(self.js["metadata"], self.METADATA,
                                           self.cache_rel_file)

    def __getitem__(self, lang):
        if lang not in self.caches:
            self.caches[lang] = Cache(None, self.cache_rel_file)
        return self.caches[lang]

    def _check_recompression(self):
        needed = self.ondisk_compression != self.wanted_compression
        if needed:
            MSG = "Recompression requested for {} " \
                "(was {}, now {}): rewriting cache file"
            print(MSG.format(self.cache_rel_file,
                             self.ondisk_compression,
                             self.wanted_compression))
        return needed

    def _delete_old_caches(self):
        for _mod, ext in self.KNOWN_COMPRESSIONS.values():
            try:
                unlink(self.cache_file + ext)
            except FileNotFoundError:
                pass

    def _force_write(self, js):
        self._delete_old_caches()
        with self._open(self.wanted_compression, mode="wt") as cache:
            json.dump(js, cache, indent=2)
        self.js, self.ondisk_compression = js, self.wanted_compression

    def _write(self):
        js = { "metadata": self.METADATA,
               **{ self.LANG_PREFIX + lang: c.data
                   for (lang, c) in sorted(self.caches.items()) } }
        if js != self.js or self._check_recompression():
            self._force_write(js)

def CacheSet(cache_root: "Optional[_Path]", doc_path: "_Path",
             cache_compression: "Optional[str]") -> BaseCacheSet:
    cls = FileCacheSet if cache_root is not None else TrivialCacheSet
    return cls(cache_root, doc_path, cache_compression)
