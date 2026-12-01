"""
Tests for the ownership boundary between the query cache / storage reads
and the documents delivered to callers.

Documents returned by ``search``, ``get`` and ``all`` own their data:
mutating them (including nested lists/dicts) must neither corrupt the
query cache nor modify the actual storage, and already delivered
documents must not change when the table is later updated.
"""

import pytest

from tinydb import TinyDB, where
from tinydb.storages import JSONStorage, MemoryStorage
from tinydb.table import Document, Table


def make_shared_documents():
    """
    Build two documents that share part of their source structure
    (the very same nested dict/list objects).
    """
    shared = {'tags': ['a', 'b'], 'meta': {'score': 1}}
    return shared, [
        {'name': 'first', 'shared': shared},
        {'name': 'second', 'shared': shared},
    ]


def assert_pristine(docs):
    assert [dict(doc) for doc in docs] == [
        {'name': 'first', 'shared': {'tags': ['a', 'b'],
                                     'meta': {'score': 1}}},
        {'name': 'second', 'shared': {'tags': ['a', 'b'],
                                      'meta': {'score': 1}}},
    ]


def test_returned_documents_do_not_alias_storage_or_cache():
    storage = MemoryStorage()
    table = Table(storage, '_default')
    _, docs = make_shared_documents()
    table.insert_multiple(docs)

    query = where('name').exists()

    # Prime the query cache, then mutate nested values of the result
    results = table.search(query)
    results[0]['shared']['tags'].append('mutated')
    results[0]['shared']['meta']['score'] = 99
    results[1]['shared']['tags'].append('mutated')

    # All three read entry points deliver pristine data ...
    assert_pristine(table.search(query))  # cache hit
    assert_pristine(table.all())          # __iter__
    assert_pristine([table.get(doc_id=1), table.get(doc_id=2)])
    assert_pristine(table.get(doc_ids=[1, 2]))
    assert_pristine([table.get(query),
                     table.get(where('name') == 'second')])

    # ... and the actual storage is untouched, including the structure
    # both records originally shared
    raw = storage.memory['_default']
    assert raw['1']['shared'] == {'tags': ['a', 'b'], 'meta': {'score': 1}}
    assert raw['2']['shared'] == {'tags': ['a', 'b'], 'meta': {'score': 1}}


def test_delivered_documents_do_not_follow_later_updates():
    storage = MemoryStorage()
    table = Table(storage, '_default')
    _, docs = make_shared_documents()
    table.insert_multiple(docs)

    query = where('name').exists()

    # Save a first result and keep it alive
    saved = table.search(query)
    saved_single = table.get(doc_id=1)

    # Formally update the same item and another item
    updated = table.update({'shared': {'tags': ['x'], 'meta': {'score': 2}}},
                           doc_ids=[1, 2])
    assert updated == [1, 2]

    # The previously delivered results don't follow the update
    assert_pristine(saved)
    assert saved_single['shared'] == {'tags': ['a', 'b'],
                                      'meta': {'score': 1}}

    # New queries see the updated data (no stale cache reads)
    for doc in table.search(query):
        assert doc['shared'] == {'tags': ['x'], 'meta': {'score': 2}}
    assert table.get(doc_id=1)['shared'] == {'tags': ['x'],
                                             'meta': {'score': 2}}
    assert all(doc['shared']['meta']['score'] == 2 for doc in table.all())


class CountingMemoryStorage(MemoryStorage):
    """A MemoryStorage that counts real reads and writes."""

    def __init__(self):
        super().__init__()
        self.read_count = 0
        self.write_count = 0

    def read(self):
        self.read_count += 1
        return super().read()

    def write(self, data):
        self.write_count += 1
        return super().write(data)


class SelfCachingQuery:
    """
    A custom query that caches temporary objects (the documents it was
    evaluated against) itself.
    """

    def __init__(self, name):
        self.name = name
        self.evaluations = 0
        self.seen = []

    def __call__(self, doc):
        self.evaluations += 1
        self.seen.append(doc)
        return doc.get('name') == self.name

    def __hash__(self):
        return hash((SelfCachingQuery, self.name))

    def is_cacheable(self):
        return True


class NonCacheableQuery(SelfCachingQuery):
    def is_cacheable(self):
        return False


def test_custom_query_cacheability_and_real_read_counts():
    storage = CountingMemoryStorage()
    table = Table(storage, '_default')
    _, docs = make_shared_documents()
    table.insert_multiple(docs)
    assert storage.write_count == 1

    # A cacheable custom query hits the storage only on the first search
    query = SelfCachingQuery('first')
    first = table.search(query)
    reads_after_first = storage.read_count
    evaluations_after_first = query.evaluations

    second = table.search(query)  # served from the query cache
    assert storage.read_count == reads_after_first
    assert query.evaluations == evaluations_after_first
    assert second == first

    # Mutating a delivered document doesn't corrupt the cached result ...
    second[0]['shared']['meta']['score'] = 99
    third = table.search(query)
    assert third[0]['shared']['meta']['score'] == 1
    assert storage.read_count == reads_after_first

    # ... and doesn't leak into the temporary objects the query itself
    # cached while being evaluated
    assert all(seen['shared']['meta']['score'] == 1
               for seen in query.seen if seen.get('name') == 'first')

    # A non-cacheable query re-reads the storage on every search
    uncached = NonCacheableQuery('first')
    table.search(uncached)
    reads = storage.read_count
    table.search(uncached)
    assert storage.read_count > reads

    # A formal update invalidates the cache: the next search re-reads
    table.update({'name': 'renamed'}, doc_ids=[1])
    assert storage.read_count > reads
    reads = storage.read_count
    assert table.search(query) == []
    assert storage.read_count > reads


def test_serialization_failure_keeps_content_readable(tmp_path):
    path = str(tmp_path / 'test.db')
    db = TinyDB(path, storage=JSONStorage)
    _, docs = make_shared_documents()
    db.insert_multiple(docs)

    query = where('name').exists()

    # Content is readable before the failure
    assert_pristine(db.search(query))

    # An update carrying a non-JSON-serializable value fails
    with pytest.raises(TypeError):
        db.update({'bad': object()}, doc_ids=[1])

    # The content is still re-readable afterwards, both through the
    # (still valid) cache and through a fresh read from disk
    assert_pristine(db.search(query))
    db.clear_cache()
    assert_pristine(db.search(query))
    assert_pristine(TinyDB(path, storage=JSONStorage).all())
    db.close()


def test_ownership_boundary_with_json_storage(tmp_path):
    path = str(tmp_path / 'test.db')
    db = TinyDB(path, storage=JSONStorage)
    _, docs = make_shared_documents()
    db.insert_multiple(docs)

    query = where('name').exists()

    results = db.search(query)
    results[0]['shared']['tags'].append('mutated')
    results[0]['shared']['meta']['score'] = 99

    assert_pristine(db.search(query))
    assert_pristine(db.all())
    assert_pristine([db.get(doc_id=1), db.get(doc_id=2)])

    # A fresh instance reads the untouched data from disk
    assert_pristine(TinyDB(path, storage=JSONStorage).all())
    db.close()


class CustomDocId(int):
    pass


class CustomDocument(Document):
    """A Document subclass with a custom doc_id type."""

    def __init__(self, value, doc_id):
        super().__init__(value, CustomDocId(doc_id))


class CustomTable(Table):
    document_class = CustomDocument


def test_ownership_boundary_with_document_subclass():
    storage = MemoryStorage()
    table = CustomTable(storage, '_default')
    _, docs = make_shared_documents()
    table.insert_multiple(docs)

    query = where('name').exists()

    results = table.search(query)
    assert all(type(doc) is CustomDocument for doc in results)
    assert all(type(doc.doc_id) is CustomDocId for doc in results)

    # Mutating nested values of a delivered subclassed document
    results[0]['shared']['tags'].append('mutated')

    # Neither the cache nor the storage is affected ...
    fresh = table.search(query)
    assert_pristine(fresh)
    assert_pristine(table.all())

    # ... and the boundary preserves the document and doc_id classes
    assert all(type(doc) is CustomDocument for doc in fresh)
    assert all(type(doc.doc_id) is CustomDocId for doc in fresh)
    assert [doc.doc_id for doc in fresh] == [1, 2]
    assert type(table.get(doc_id=1)) is CustomDocument
    assert type(table.get(doc_id=1).doc_id) is CustomDocId
