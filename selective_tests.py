import unittest

import jsonpatch
from jsonpatch import JsonPatch

from selective import (SelectivePatchBlocked, apply_selective,
                       plan_selective)


def make_doc():
    return {
        'profiles': {'main': {'replicas': 1}},
        'runtime': {'replicas': 1, 'mode': 'a'},
        'runtime-extra': {'debug': False},
        'config': {'a/b~c': {'weight': 7}},
    }


def make_patch():
    return [
        {'op': 'replace', 'path': '/profiles/main/replicas', 'value': 3},
        {'op': 'test', 'path': '/profiles/main/replicas', 'value': 3},
        {'op': 'copy', 'from': '/profiles/main/replicas',
         'path': '/runtime/replicas'},
        {'op': 'replace', 'path': '/runtime-extra/debug', 'value': True},
        {'op': 'copy', 'from': '/config/a~1b~0c/weight',
         'path': '/runtime/weight'},
    ]


class SelectivePlanTests(unittest.TestCase):

    def test_region_matching_is_segment_based(self):
        plan = plan_selective(make_patch(), '/runtime')
        selected_paths = [op.op['path'] for op in plan.selected]
        self.assertIn('/runtime/replicas', selected_paths)
        self.assertIn('/runtime/weight', selected_paths)
        self.assertNotIn('/runtime-extra/debug', selected_paths)
        skipped_paths = [op.op['path'] for op in plan.skipped]
        self.assertIn('/runtime-extra/debug', skipped_paths)

    def test_region_contains_region_root_itself(self):
        patch = [{'op': 'replace', 'path': '/runtime', 'value': {}}]
        plan = plan_selective(patch, '/runtime')
        self.assertEqual(len(plan.selected), 1)

    def test_dependencies_report_version_and_segments(self):
        plan = plan_selective(make_patch(), '/runtime', doc=make_doc())
        deps = {read.pointer: read for _, read in plan.dependencies}

        updated = deps['/profiles/main/replicas']
        self.assertEqual(updated.value, 3)
        self.assertEqual(updated.version, 'written by operation #0')
        self.assertEqual(updated.segments, ['profiles', 'main', 'replicas'])

        escaped = deps['/config/a~1b~0c/weight']
        self.assertEqual(escaped.value, 7)
        self.assertEqual(escaped.version, 'original document')
        self.assertEqual(escaped.segments, ['config', 'a/b~c', 'weight'])

    def test_render_lists_decoded_segments(self):
        plan = plan_selective(make_patch(), '/runtime', doc=make_doc())
        text = plan.render()
        self.assertIn('/config/a~1b~0c/weight', text)
        self.assertIn("'a/b~c'", text)
        self.assertIn('/runtime-extra/debug', text)

    def test_plan_without_document_leaves_versions_unknown(self):
        plan = plan_selective(make_patch(), '/runtime')
        deps = {read.pointer: read for _, read in plan.dependencies}
        self.assertIsNone(deps['/profiles/main/replicas'].version)
        self.assertIn('unknown', plan.render())

    def test_move_from_outside_is_a_violation(self):
        patch = [{'op': 'move', 'from': '/profiles/main',
                  'path': '/runtime/main'}]
        plan = plan_selective(patch, '/runtime', doc=make_doc())
        self.assertEqual(len(plan.violations), 1)
        self.assertEqual(plan.selected, [])


class ApplySelectiveTests(unittest.TestCase):

    def test_blocked_when_prerequisite_missing(self):
        doc = make_doc()
        with self.assertRaises(SelectivePatchBlocked) as ctx:
            apply_selective(doc, make_patch(), '/runtime')
        message = str(ctx.exception)
        self.assertIn('/profiles/main/replicas', message)
        self.assertIn('written by operation #0', message)
        self.assertEqual(doc, make_doc())

    def test_applies_once_prerequisite_is_satisfied(self):
        doc = make_doc()
        ready = JsonPatch(make_patch()[:2]).apply(doc)
        result = apply_selective(ready, make_patch(), '/runtime')

        full = jsonpatch.apply_patch(doc, make_patch())
        self.assertEqual(result['runtime'], full['runtime'])
        self.assertEqual(result['runtime-extra'], make_doc()['runtime-extra'])
        self.assertEqual(result['profiles'], ready['profiles'])
        self.assertEqual(ready['runtime'], make_doc()['runtime'])

    def test_blocked_result_mentions_expected_and_actual_values(self):
        try:
            apply_selective(make_doc(), make_patch(), '/runtime')
        except SelectivePatchBlocked as ex:
            self.assertIn('3', str(ex))
            self.assertIn('1', str(ex))
        else:
            self.fail('expected SelectivePatchBlocked')

    def test_move_from_outside_is_blocked(self):
        patch = [{'op': 'move', 'from': '/profiles/main',
                  'path': '/runtime/main'}]
        with self.assertRaises(SelectivePatchBlocked):
            apply_selective(make_doc(), patch, '/runtime')

    def test_empty_region_selects_everything(self):
        doc = make_doc()
        result = apply_selective(doc, make_patch(), '')
        self.assertEqual(result, jsonpatch.apply_patch(doc, make_patch()))

    def test_accepts_jsonpatch_instance(self):
        doc = make_doc()
        ready = JsonPatch(make_patch()[:2]).apply(doc)
        result = apply_selective(ready, JsonPatch(make_patch()), '/runtime')
        self.assertEqual(result['runtime']['replicas'], 3)

    def test_in_place(self):
        ready = JsonPatch(make_patch()[:2]).apply(make_doc())
        result = apply_selective(ready, make_patch(), '/runtime',
                                 in_place=True)
        self.assertIs(result, ready)
        self.assertEqual(ready['runtime']['replicas'], 3)
        self.assertEqual(ready['runtime-extra'], {'debug': False})

    def test_full_apply_still_matches_selective_region(self):
        doc = make_doc()
        full = jsonpatch.apply_patch(doc, make_patch())
        ready = JsonPatch(make_patch()[:2]).apply(doc)
        selective = apply_selective(ready, make_patch(), '/runtime')
        self.assertEqual(selective['runtime'], full['runtime'])


if __name__ == '__main__':
    unittest.main()
