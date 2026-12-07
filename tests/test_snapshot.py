# -*- coding: utf-8 -*-
import unittest

from aioresponses import UnrecordedValue, snapshot_value


class Uncopyable:
    def __deepcopy__(self, memo):
        raise TypeError('not copyable')


class SnapshotValueTestCase(unittest.TestCase):

    def test_primitives_are_returned_as_is(self):
        for value in (1, 1.5, True, 'text', b'bytes', None):
            self.assertIs(snapshot_value(value), value)

    def test_mutable_containers_are_detached_from_the_source(self):
        source = {'rows': [1, 2], 'nested': {'key': ['a']}}
        snap = snapshot_value(source)

        source['rows'].append(3)
        source['nested']['key'].append('b')

        self.assertEqual(snap, {'rows': [1, 2], 'nested': {'key': ['a']}})

    def test_shared_identity_is_preserved_within_one_snapshot(self):
        shared = [1, 2]
        snap = snapshot_value({'first': shared, 'second': shared})

        self.assertIs(snap['first'], snap['second'])

    def test_equal_but_distinct_objects_remain_distinct(self):
        snap = snapshot_value({'first': [1, 2], 'second': [1, 2]})

        self.assertEqual(snap['first'], snap['second'])
        self.assertIsNot(snap['first'], snap['second'])

    def test_uncopyable_sibling_does_not_lose_other_fields(self):
        snap = snapshot_value({
            'safe': [1, 2],
            'handle': Uncopyable(),
            'still_safe': {'value': 3},
        })

        self.assertEqual(snap['safe'], [1, 2])
        self.assertEqual(snap['still_safe'], {'value': 3})
        marker = snap['handle']
        self.assertIsInstance(marker, UnrecordedValue)
        self.assertEqual(marker.field, 'handle')
        self.assertEqual(marker.type_name, 'Uncopyable')

    def test_nested_uncopyable_value_reports_full_path(self):
        snap = snapshot_value({
            'outer': [{'inner': Uncopyable()}],
        })

        marker = snap['outer'][0]['inner']
        self.assertIsInstance(marker, UnrecordedValue)
        self.assertEqual(marker.field, 'outer[0].inner')

    def test_nested_uncopyable_value_inside_tuple_keeps_index_path(self):
        snap = snapshot_value({'items': (1, Uncopyable())})

        marker = snap['items'][1]
        self.assertIsInstance(marker, UnrecordedValue)
        self.assertEqual(marker.field, 'items[1]')

    def test_tuples_and_sets_are_snapshot_too(self):
        snap = snapshot_value({'t': (1, [2]), 's': {1, 2}})

        self.assertEqual(snap['t'], (1, [2]))
        self.assertEqual(snap['s'], {1, 2})

    def test_circular_references_are_handled(self):
        source = {'name': 'root'}
        source['self'] = source

        snap = snapshot_value(source)

        self.assertIs(snap, snap['self'])
        self.assertEqual(snap['name'], 'root')

    def test_marker_repr_describes_location(self):
        marker = UnrecordedValue(field='kwargs.data', type_name='generator')

        self.assertEqual(
            repr(marker),
            '<UnrecordedValue at kwargs.data: generator>',
        )


if __name__ == '__main__':
    unittest.main()
