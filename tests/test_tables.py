import re

import pytest

from tinydb import where
from tinydb.storages import MemoryStorage
from tinydb.table import Document, Table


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


def test_auto_ids_are_shared_between_table_handles():
    storage = MemoryStorage()
    table_a = Table(storage, 'shared')
    table_b = Table(storage, 'shared')
    other = Table(storage, 'other')

    assert table_a.insert({'value': 'a1'}) == 1
    assert table_b.insert({'value': 'b2'}) == 2
    assert table_b.insert(Document({'value': 'explicit'}, 20)) == 20
    assert other.insert(Document({'value': 'other100'}, 100)) == 100
    assert other.insert(Document({'value': 'other2'}, 2)) == 2

    # The high ID in ``other`` must not affect this table's allocation range.
    assert table_a.insert_multiple([
        {'value': 'auto21'},
        {'value': 'auto22'},
    ]) == [21, 22]

    assert table_b.insert({'value': 'b23'}) == 23
    assert table_a.insert_multiple([
        Document({'value': 'explicit30'}, 30),
        {'value': 'auto31'},
    ]) == [30, 31]

    # IDs are scoped to a table even when both tables use the same storage.
    assert other.insert({'value': 'other101'}) == 101

    assert {
        doc.doc_id: doc['value'] for doc in table_a.all()
    } == {
        1: 'a1',
        2: 'b2',
        20: 'explicit',
        21: 'auto21',
        22: 'auto22',
        23: 'b23',
        30: 'explicit30',
        31: 'auto31',
    }
    assert {
        doc.doc_id: doc['value'] for doc in other.all()
    } == {
        2: 'other2',
        100: 'other100',
        101: 'other101',
    }

    with pytest.raises(ValueError, match='Document with ID 20 already exists'):
        table_a.insert(Document({'value': 'duplicate'}, 20))


def test_failed_batch_ids_are_not_confirmed_or_leaked():
    class RejectingStorage(MemoryStorage):
        reject_writes = False

        def write(self, data):
            if self.reject_writes:
                raise OSError('write rejected')
            super().write(data)

    storage = RejectingStorage()
    table_a = Table(storage, 'shared')
    table_b = Table(storage, 'shared')

    assert table_a.insert({'value': 'a1'}) == 1
    assert table_b.insert({'value': 'b2'}) == 2
    assert table_b.insert(Document({'value': 'explicit10'}, 10)) == 10

    def failing_documents():
        yield {'value': 'uncommitted11'}
        yield {'value': 'uncommitted12'}
        raise RuntimeError('iterator failed')

    with pytest.raises(RuntimeError, match='iterator failed'):
        table_a.insert_multiple(failing_documents())

    assert {
        doc.doc_id: doc['value'] for doc in table_a.all()
    } == {
        1: 'a1',
        2: 'b2',
        10: 'explicit10',
    }
    assert table_a.get(doc_id=2) == {'value': 'b2'}

    storage.reject_writes = True
    with pytest.raises(OSError, match='write rejected'):
        table_a.insert_multiple([
            {'value': 'uncommitted11'},
            {'value': 'uncommitted12'},
        ])
    with pytest.raises(OSError, match='write rejected'):
        table_a.insert({'value': 'uncommitted11'})
    storage.reject_writes = False

    assert {
        doc.doc_id: doc['value'] for doc in table_a.all()
    } == {
        1: 'a1',
        2: 'b2',
        10: 'explicit10',
    }
    assert table_a.get(doc_id=2) == {'value': 'b2'}

    assert table_b.insert({'value': 'b11'}) == 11
    assert table_a.insert_multiple([
        {'value': 'auto12'},
        Document({'value': 'explicit20'}, 20),
        {'value': 'auto21'},
    ]) == [12, 20, 21]

    assert {
        doc.doc_id: doc['value'] for doc in table_a.all()
    } == {
        1: 'a1',
        2: 'b2',
        10: 'explicit10',
        11: 'b11',
        12: 'auto12',
        20: 'explicit20',
        21: 'auto21',
    }
