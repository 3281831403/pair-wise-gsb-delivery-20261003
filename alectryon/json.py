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

from enum import Enum
import json
import pickle
import re
from collections import namedtuple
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

class LookupStatus(str, Enum):
    """Outcome of looking a single cache entry up.

    The four states deliberately separate "same coarse class" from "same
    underlying value": two distinct inputs may share a class without being
    interchangeable, so a class-only match can never be served as a cached
    answer, and an unsatisfiable premise is reported separately from a genuine
    counterexample.
    """

    EXACT = "exact"
    """The requested value matches a recorded entry exactly (same class and
    same underlying value): the cached annotation may be reused."""

    SAME_CLASS = "same_class"
    """A recorded entry belongs to the same class as the request, but its
    underlying value differs: the class is preserved but the value is not, so
    the entry must be recomputed."""

    INCONCLUSIVE = "inconclusive"
    """No recorded entry carries enough evidence to decide the request: the
    class itself is unknown, so neither equality nor class membership follows."""

    UNSATISFIABLE = "unsatisfiable"
    """The request's premise cannot be satisfied (for example, its class label
    is unknown to the active classifier): distinct from a real counterexample."""

class Classifier:
    """Map raw values to coarse, section-specific classes.

    A classifier captures the "classification semantics" of a section: values
    in the same class are interchangeable *for classification purposes only*.
    Class membership never implies value equality, and conclusions that depend
    on the original value must not be inferred from a class match.

    Subclasses override :meth:`classify` (returning a hashable, JSON-friendly
    label) and set :attr:`name`; two classifiers with the same ``name`` and
    ``params`` describe the same rule, so changing either one invalidates any
    cache recorded under the old rule.
    """

    name: str = "identity"

    def __init__(self, params: Optional[Dict[str, Any]] = None):
        self.params: Dict[str, Any] = self.normalize(params or {})

    @staticmethod
    def normalize(obj: Any) -> Any:
        if isinstance(obj, (list, tuple)):
            return [Classifier.normalize(o) for o in obj]
        if isinstance(obj, dict):
            return {k: Classifier.normalize(v) for (k, v) in sorted(obj.items())}
        return obj

    def classify(self, value: Any) -> Any:
        """Return the class label of `value` (``None`` if no class applies)."""
        return value

    @property
    def descriptor(self) -> Dict[str, Any]:
        """Stable description of the rule in force for this section."""
        return {"name": self.name, "params": self.params}

    def lookup(self, value: Any, entries: "Dict[Any, CacheEntry]") -> "LookupResult":
        """Classify `value` against the already-recorded `entries`.

        An exact value hit proves value equality; a class-only hit proves mere
        class membership; an unknown class makes the premise unsatisfiable; and
        a known class with no recorded representative is inconclusive.
        """
        exact = entries.get(value)
        if exact is not None:
            return LookupResult(LookupStatus.EXACT, exact)
        label = self.classify(value)
        if label is None:
            return LookupResult(LookupStatus.UNSATISFIABLE, None)
        representative = entries_by_class(entries).get(label)
        if representative is None:
            return LookupResult(LookupStatus.INCONCLUSIVE, None)
        return LookupResult(LookupStatus.SAME_CLASS, representative)

class IdentityClassifier(Classifier):
    """Default rule: every value is its own class.

    With this classifier a class match *is* an equality match, so no spurious
    ``SAME_CLASS`` results are ever produced.
    """

    name = "identity"

class ParityClassifier(Classifier):
    """Example section-specific rule: group integer values by parity.

    Two distinct even numbers land in the same class, but they keep different
    underlying values: a lookup for one of them against a cache that only saw
    the other returns :data:`LookupStatus.SAME_CLASS`, never an exact match.
    Non-integer values have no parity class and are reported as
    :data:`LookupStatus.UNSATISFIABLE`.
    """

    name = "parity"

    def classify(self, value: Any) -> Any:
        try:
            return "even" if int(value) % 2 == 0 else "odd"
        except (TypeError, ValueError):
            return None

CLASSIFIERS = {
    IdentityClassifier.name: IdentityClassifier,
    ParityClassifier.name: ParityClassifier,
}

def classifier_by_name(name: str, params: "Optional[Dict[str, Any]]" = None) -> Classifier:
    try:
        cls = CLASSIFIERS[name]
    except KeyError:
        raise ValueError("Unknown cache classifier: {}".format(name))
    return cls(params)

class LookupResult(namedtuple("LookupResult", "status entry")):
    @property
    def reusable(self) -> bool:
        """Whether the recorded annotation can safely be served as-is."""
        return self.status is LookupStatus.EXACT

def entries_by_class(entries: "Dict[Any, CacheEntry]") -> Dict[Any, "CacheEntry"]:
    classes: Dict[Any, CacheEntry] = {}
    for entry in entries.values():
        classes.setdefault(entry.label, entry)
    return classes

class CacheEntry(namedtuple("CacheEntry", "value label annotated")):
    """One recorded value together with its class and cached annotation."""

class Cache:
    def __init__(self, data, cache_file):
        self.data = data
        self.cache_file = cache_file
        self.serializer = PlainSerializer
        self.classifier: Classifier = IdentityClassifier()

    @staticmethod
    def normalize(obj: Any) -> Any:
        return Classifier.normalize(obj)

    def _rule_changed(self, metadata, classifier):
        recorded = (self.data or {}).get("classifier")
        return recorded != self.normalize(classifier.descriptor)

    def _entries(self):
        """Decode the per-value entries of an up-to-date cache record."""
        chunks = self.data.get("chunks", [])
        labels = self.data.get("labels")
        annotated = self.serializer.decode(
            self.data.get("annotated"), CacheState(self.data.get("memo", {})))
        if labels is None:
            labels = [self.classifier.classify(chunk) for chunk in chunks]
        return [CacheEntry(chunk, label, ann)
                for chunk, label, ann in zip(chunks, labels, annotated)]

    def _validate(self, chunks, metadata):
        # Note that we validate "metadata" but not "driver".  This is to prevent
        # Coq upgrades from invalidating caches.  It's easy to force invalidation
        # by hand (delete the caches), whereas automatic invalidation on Coq
        # upgrades would make it a pain to keep a collection of examples (say, a
        # blog) with dependencies on different libraries and Coq versions.
        return (self.data is not None
           and validate_metadata(self.data["metadata"], metadata, self.cache_file)
           and validate_data(self.data.get("chunks"), chunks, self.cache_file))

    def get(self, chunks, metadata, classifier: "Optional[Classifier]" = None):
        """Return the cached annotation only when every chunk matches exactly.

        A whole-group hit still requires per-value equality for every chunk:
        chunks that merely share a class, or for which the evidence is
        insufficient, force a recomputation instead of reusing a stale answer.
        """
        classifier = classifier or self.classifier
        chunks = self.normalize(chunks)
        metadata = self.normalize(metadata)
        if not self._validate(chunks, metadata) or self._rule_changed(metadata, classifier):
            if self.data is not None and self._rule_changed(metadata, classifier):
                MSG = "Classifier changed in {}: recomputing"
                print(MSG.format(self.cache_file))
            return None
        return self.serializer.decode(self.data.get("annotated"),
                                      CacheState(self.data.get("memo", {})))

    def lookup(self, chunk, metadata, classifier: "Optional[Classifier]" = None):
        """Look a single `chunk` up, distinguishing the four ``LookupStatus``es.

        Returns a :class:`LookupResult`; the annotation is only present (and
        reusable) on an :data:`LookupStatus.EXACT` match.
        """
        classifier = classifier or self.classifier
        chunk = self.normalize(chunk)
        metadata = self.normalize(metadata)
        if self.data is None or not validate_metadata(
                self.data["metadata"], metadata, self.cache_file) \
                or self._rule_changed(metadata, classifier):
            # No usable record: decide whether the premise itself is satisfiable
            # before falling back to "not enough evidence".
            if classifier.classify(chunk) is None:
                return LookupResult(LookupStatus.UNSATISFIABLE, None)
            return LookupResult(LookupStatus.INCONCLUSIVE, None)
        entries = {entry.value: entry for entry in self._entries()}
        return classifier.lookup(chunk, entries)

    @property
    def driver_info(self):
        return core.DriverInfo(*self.data.get("driver", ("Coq+SerAPI", "??")))

    def put(self, chunks, metadata, annotated, driver,
            classifier: "Optional[Classifier]" = None):
        classifier = classifier or self.classifier
        memo = CacheState()
        annotated = self.serializer.encode(annotated, memo)
        memo_dict = { "memo": memo.persistent } if memo.persistent else {}
        chunks = list(chunks)
        labels = [classifier.classify(chunk) for chunk in chunks]
        self.data = {"driver": self.normalize(driver),
                     "metadata": self.normalize(metadata),
                     "classifier": self.normalize(classifier.descriptor),
                     "chunks": chunks,
                     "labels": labels,
                     "annotated": annotated,
                     **memo_dict}

    def update(self, chunks: "List[str]", driver: "Driver",
               classifier: "Optional[Classifier]" = None
               ) -> "Tuple[List[List[Fragment]], List[LookupStatus]]":
        """Annotate `chunks`, reusing only exact per-value cache hits.

        Each chunk is classified independently, so a non-exact match on one
        chunk never discards the exact conclusions recorded for the others:
        :meth:`lookup` still reports every per-chunk status in order, while the
        driver reruns the whole stateful group and the fresh results replace the
        record instead of serving a same-class answer as if it were equal.
        """
        classifier = classifier or self.classifier
        self.classifier = classifier
        normalized = self.normalize(chunks)
        # Run the whole-group validation first so that stale metadata and
        # changed contents still emit their usual diagnostics.
        whole_group = self.get(chunks, driver.metadata, classifier)
        statuses = [self.lookup(chunk, driver.metadata, classifier).status
                    for chunk in chunks]
        if whole_group is not None and all(
                status is LookupStatus.EXACT for status in statuses):
            annotated = whole_group
            return annotated, statuses
        if any(status is LookupStatus.SAME_CLASS for status in statuses):
            MSG = "Class-only cache match in {}: recomputing affected entries"
            print(MSG.format(self.cache_file))
        fresh = driver.annotate(list(normalized))
        self.put(chunks, driver.metadata, fresh, driver.version_info(), classifier)
        statuses = [LookupStatus.EXACT for _ in chunks]
        return fresh, statuses

class BaseCacheSet:
    def __init__(self, classifier: "Optional[Classifier]" = None):
        self.classifier = classifier or IdentityClassifier()

    def __enter__(self) -> "Self":
        raise NotImplementedError()
    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        raise NotImplementedError()
    def __getitem__(self, lang) -> Cache:
        raise NotImplementedError()

class TrivialCacheSet(BaseCacheSet):
    def __init__(self, *_args, classifier: "Optional[Classifier]" = None):
        super().__init__(classifier)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def __getitem__(self, lang):
        cache = Cache(None, None)
        cache.classifier = self.classifier
        return cache

class FileCacheSet(BaseCacheSet):
    CACHE_VERSION = "3"

    LANG_PREFIX = "&"
    METADATA = {"cache_version": CACHE_VERSION}

    KNOWN_COMPRESSIONS = {
        "none": ("builtins", ""),
        "gzip": ("gzip", ".gz"),
        "xz": ("lzma", ".xz"),
    }

    def __init__(self, cache_root: _Path, doc_path: _Path, cache_compression,
                 classifier: "Optional[Classifier]" = None):
        super().__init__(classifier)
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
            contents = {
                "metadata": {"cache_version": "2"},
                cls.LANG_PREFIX + "coq":
                    {"metadata": contents.pop("metadata"), **contents}}
        if contents.get("metadata", {}).get("cache_version") == "2":
            top_metadata = {k: v for k, v in metadata.items()
                            if k != "cache_version"}
            upgraded = {}
            for key, record in contents.items():
                if not key.startswith(cls.LANG_PREFIX) or not isinstance(record, dict):
                    upgraded[key] = record
                    continue
                record = dict(record)
                record.setdefault("classifier", IdentityClassifier().descriptor)
                if "labels" not in record and "chunks" in record:
                    # v2 caches predate classifiers: every value was its own
                    # class, so the identity labels recover the old semantics.
                    record["labels"] = list(record["chunks"])
                upgraded[key] = record
            contents = upgraded
            contents["metadata"] = top_metadata
        else:
            return contents
        contents.pop("metadata", None)
        return {"metadata": cls.METADATA, **contents}

    def _read_caches(self):
        assert self.js is not None
        caches = {key[len(self.LANG_PREFIX):]: Cache(data, self.cache_rel_file)
                for key, data in sorted(self.js.items())
                if key.startswith(self.LANG_PREFIX)}
        for cache in caches.values():
            cache.classifier = self.classifier
        return caches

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
            cache = Cache(None, self.cache_rel_file)
            cache.classifier = self.classifier
            self.caches[lang] = cache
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
             cache_compression: "Optional[str]",
             classifier: "Optional[Classifier]" = None) -> BaseCacheSet:
    cls = FileCacheSet if cache_root is not None else TrivialCacheSet
    return cls(cache_root, doc_path, cache_compression, classifier)
