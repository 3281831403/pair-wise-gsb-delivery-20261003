import re

import pytest

from tinydb import TinyDB, where
from tinydb.storages import MemoryStorage


def test_next_id(db):
    db.truncate()

    assert db._get_next_id() == 1
    assert db._get_next_id() == 2
    assert db._get_next_id() == 3


def test_tables_list(db):
    db.table('table1').insert({'a': 1})
    db.table('table2').insert({'a': 1})

    assert db.tables() == {'_default', 'table1', 'table2'}


def test_one_table(db):
    table1 = db.table('table1')

    table1.insert_multiple({'int': 1, 'char': c} for c in 'abc')

    assert table1.get(where('int') == 1)['char'] == 'a'
    assert table1.get(where('char') == 'b')['char'] == 'b'


def test_multiple_tables(db):
    table1 = db.table('table1')
    table2 = db.table('table2')
    table3 = db.table('table3')

    table1.insert({'int': 1, 'char': 'a'})
    table2.insert({'int': 1, 'char': 'b'})
    table3.insert({'int': 1, 'char': 'c'})

    assert table1.count(where('char') == 'a') == 1
    assert table2.count(where('char') == 'b') == 1
    assert table3.count(where('char') == 'c') == 1

    db.drop_tables()

    assert len(table1) == 0
    assert len(table2) == 0
    assert len(table3) == 0


def test_caching(db):
    table1 = db.table('table1')
    table2 = db.table('table1')

    assert table1 is table2


def test_table_views_are_cached_per_configuration(db):
    table = db.table('table1')
    uncached = db.table('table1', cache_size=0)

    assert table is db.table('table1')
    assert uncached is db.table('table1', cache_size=0)
    assert db.table(
        'table1', cache_size=0, persist_empty=False
    ) is uncached
    assert table is not uncached
    assert db.table(
        'table1', cache_size=db.table_class.default_query_cache_capacity
    ) is table


def test_table_views_share_data_and_invalidate_caches(db):
    table = db.table('table1')
    uncached = db.table('table1', cache_size=0)

    doc_id = table.insert({'kind': 'old'})
    old_query = where('kind') == 'old'
    new_query = where('kind') == 'new'

    assert [doc.doc_id for doc in table.search(old_query)] == [doc_id]
    assert old_query in table._query_cache

    new_doc_id = uncached.insert({'kind': 'new'})
    uncached.update({'kind': 'new'}, doc_ids=[doc_id])

    assert table.search(old_query) == []
    assert [doc.doc_id for doc in table.search(new_query)] == [
        doc_id, new_doc_id
    ]

    uncached.search(new_query)
    table.remove(doc_ids=[new_doc_id])
    assert [doc.doc_id for doc in uncached.search(new_query)] == [doc_id]

    table.truncate()
    assert table.all() == []
    assert uncached.all() == []


def test_table_views_share_document_ids(db):
    table = db.table('table1')
    uncached = db.table('table1', cache_size=0)

    assert table.insert({'int': 1}) == 1
    assert uncached.insert({'int': 2}) == 2
    assert table.insert({'int': 3}) == 3

    assert [doc.doc_id for doc in uncached.all()] == [1, 2, 3]


def test_failed_write_keeps_query_cache_and_storage():
    class FailingStorage(MemoryStorage):
        def __init__(self):
            super().__init__()
            self.fail = False

        def write(self, data):
            if self.fail:
                raise IOError('write failed')

            super().write(data)

    db = TinyDB(storage=FailingStorage)
    table = db.table('table1')
    uncached = db.table('table1', cache_size=0)

    doc_id = table.insert({'int': 1})
    table.insert({'int': 2})
    query = where('int') == 1

    assert [doc.doc_id for doc in table.search(query)] == [doc_id]

    db.storage.fail = True
    with pytest.raises(IOError):
        uncached.update({'int': 9}, doc_ids=[doc_id])

    assert [doc.doc_id for doc in table.search(query)] == [doc_id]
    assert table.search(where('int') == 9) == []
    assert table.get(doc_id=doc_id)['int'] == 1


def test_table_views_have_independent_cache_capacities():
    class CountingStorage(MemoryStorage):
        def __init__(self):
            super().__init__()
            self.reads = 0

        def read(self):
            self.reads += 1
            return super().read()

    db = TinyDB(storage=CountingStorage)
    small = db.table('table1', cache_size=1)
    large = db.table('table1', cache_size=2)

    small.insert_multiple({'int': i} for i in range(3))

    small.search(where('int') == 0)
    small.search(where('int') == 1)
    assert len(small._query_cache) == 1

    large.search(where('int') == 0)
    large.search(where('int') == 1)
    large.search(where('int') == 2)
    assert len(large._query_cache) == 2

    small.update({'int': 3}, doc_ids=[0])
    assert len(small._query_cache) == 0
    assert len(large._query_cache) == 0


def test_query_cache(db):
    query1 = where('int') == 1

    assert db.count(query1) == 3
    assert query1 in db._query_cache

    assert db.count(query1) == 3
    assert query1 in db._query_cache

    query2 = where('int') == 0

    assert db.count(query2) == 0
    assert query2 in db._query_cache

    assert db.count(query2) == 0
    assert query2 in db._query_cache


def test_query_cache_with_mutable_callable(db):
    table = db.table('table')
    table.insert({'val': 5})

    mutable = 5
    increase = lambda x: x + mutable

    assert where('val').is_cacheable()
    assert not where('val').map(increase).is_cacheable()
    assert not (where('val').map(increase) == 10).is_cacheable()

    search = where('val').map(increase) == 10
    assert table.count(search) == 1

    # now `increase` would yield 15, not 10
    mutable = 10

    assert table.count(search) == 0
    assert len(table._query_cache) == 0


def test_zero_cache_size(db):
    table = db.table('table3', cache_size=0)
    query = where('int') == 1

    table.insert({'int': 1})
    table.insert({'int': 1})

    assert table.count(query) == 2
    assert table.count(where('int') == 2) == 0
    assert len(table._query_cache) == 0


def test_query_cache_size(db):
    table = db.table('table3', cache_size=1)
    query = where('int') == 1

    table.insert({'int': 1})
    table.insert({'int': 1})

    assert table.count(query) == 2
    assert table.count(where('int') == 2) == 0
    assert len(table._query_cache) == 1


def test_lru_cache(db):
    # Test integration into TinyDB
    table = db.table('table3', cache_size=2)
    query = where('int') == 1

    table.search(query)
    table.search(where('int') == 2)
    table.search(where('int') == 3)
    assert query not in table._query_cache

    table.remove(where('int') == 1)
    assert not table._query_cache.lru

    table.search(query)

    assert len(table._query_cache) == 1
    table.clear_cache()
    assert len(table._query_cache) == 0


def test_table_is_iterable(db):
    table = db.table('table1')

    table.insert_multiple({'int': i} for i in range(3))

    assert [r for r in table] == table.all()


def test_table_name(db):
    name = 'table3'
    table = db.table(name)
    assert name == table.name

    with pytest.raises(AttributeError):
        table.name = 'foo'


def test_table_repr(db):
    name = 'table4'
    table = db.table(name)

    assert re.match(
        r"<Table name=\'table4\', total=0, "
        r"storage=<tinydb\.storages\.(MemoryStorage|JSONStorage) object at [a-zA-Z0-9]+>>",
        repr(table))


def test_truncate_table(db):
    db.truncate()
    assert db._get_next_id() == 1


def test_persist_table(db):
    db.table("persisted", persist_empty=True)
    assert "persisted" in db.tables()

    db.table("nonpersisted", persist_empty=False)
    assert "nonpersisted" not in db.tables()


def test_persist_empty_does_not_wipe_existing_data(tmpdir):
    """persist_empty must not clear documents already stored for the table.

    See https://github.com/msiemens/tinydb/issues/636
    """
    from tinydb import TinyDB

    path = str(tmpdir.join('db.json'))
    db = TinyDB(path)
    db.table('t').insert({'a': 1})
    db.close()

    db = TinyDB(path)
    assert 't' not in db._tables
    table = db.table('t', persist_empty=True)
    assert len(table) == 1
    assert table.all() == [{'a': 1}]
    db.close()
