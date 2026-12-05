import unittest
from types import SimpleNamespace

from elftools.dwarf.die import DIE, AttributeValue


class TestDIEInheritedAttributes(unittest.TestCase):
    def _make_graph(self, *, both=True):
        primary = {}
        supplementary = {}

        supplementary_info = SimpleNamespace(
            filename='supplementary.debug',
            get_DIE_from_refaddr=lambda address: supplementary[address],
        )
        main_info = SimpleNamespace(
            filename='primary.debug',
            supplementary_dwarfinfo=supplementary_info,
            parse_debugsupinfo=lambda: b'supplementary.debug',
        )
        primary_cu = SimpleNamespace(
            cu_offset=0,
            get_DIE_from_refaddr=lambda address: primary[address],
        )
        supplementary_cu = SimpleNamespace(
            cu_offset=0,
            get_DIE_from_refaddr=lambda address: supplementary[address],
        )

        def node(mapping, cu, address, fields):
            die = object.__new__(DIE)
            die.cu = cu
            die.dwarfinfo = main_info
            die.offset = address
            die.attributes = fields
            mapping[address] = die
            return die

        attrs = {
            'line': 0,
            'DW_AT_abstract_origin': SimpleNamespace(
                form='DW_FORM_ref4', raw_value=16),
        }
        if both:
            attrs['DW_AT_specification'] = SimpleNamespace(
                form='DW_FORM_ref_sup4', raw_value=16)

        selected = node(primary, primary_cu, 4, attrs)
        local_origin = node(
            primary, primary_cu, 16,
            {'type': 'uint', 'line': 42},
        )
        node(
            supplementary, supplementary_cu, 16,
            {'name': 'copy_file', 'line': 70},
        )
        return selected, local_origin

    def test_per_attribute_inheritance_keeps_local_zero(self):
        selected, _ = self._make_graph()
        resolved = selected.get_inherited_attributes()

        self.assertEqual(resolved['line'].value, 0)
        self.assertEqual(resolved['type'].value, 'uint')
        self.assertEqual(resolved['name'].value, 'copy_file')

        # The local attribute remains exactly what the section contained.
        self.assertEqual(selected.attributes['line'], 0)

        # Both target DIEs are at offset 16, but they are in different files.
        self.assertEqual(resolved['type'].die_offset, 16)
        self.assertEqual(resolved['name'].die_offset, 16)
        self.assertEqual(resolved['type'].source.file_name, 'primary.debug')
        self.assertEqual(
            resolved['name'].source.file_name, 'supplementary.debug')
        self.assertFalse(resolved['type'].source.is_supplementary)
        self.assertTrue(resolved['name'].source.is_supplementary)

    def test_direct_reference_semantics_are_unchanged(self):
        selected, local_origin = self._make_graph()
        self.assertEqual(
            selected.get_DIE_from_attribute('DW_AT_abstract_origin'),
            local_origin,
        )

    def test_one_broken_branch_does_not_hide_other_attributes(self):
        selected, local_origin = self._make_graph(both=False)
        # Make the local abstract-origin branch loop back to the selected DIE.
        local_origin.attributes['DW_AT_specification'] = SimpleNamespace(
            form='DW_FORM_ref4', raw_value=4)

        resolved = selected.get_inherited_attributes(
            ('line', 'type', 'name', 'DW_AT_specification'))
        self.assertEqual(resolved['line'].value, 0)
        self.assertEqual(resolved['type'].value, 'uint')
        self.assertEqual(
            resolved['DW_AT_specification'].value, 4)

        # "name" was only available in the unreachable supplementary branch,
        # so the cycle prevents it from being verified.
        self.assertIn('name', resolved.unresolved)
        self.assertTrue(any(
            failure.reason == 'cycle through an active inheritance path'
            for failure in resolved.failures
        ))

    def test_specification_can_still_supply_attributes_after_cycle(self):
        selected, local_origin = self._make_graph(both=True)
        local_origin.attributes['DW_AT_specification'] = SimpleNamespace(
            form='DW_FORM_ref4', raw_value=4)

        resolved = selected.get_inherited_attributes()
        self.assertEqual(resolved['name'].value, 'copy_file')
        self.assertEqual(resolved.unresolved, set())
        self.assertTrue(any(
            failure.reason == 'cycle through an active inheritance path'
            for failure in resolved.failures
        ))

    def test_missing_reference_does_not_hide_the_specification_branch(self):
        selected, _ = self._make_graph()
        selected.cu.get_DIE_from_refaddr = lambda address: (
            self.fail('missing reference should not be read'))
        resolved = selected.get_inherited_attributes(('line', 'name'))

        self.assertEqual(resolved['line'].value, 0)
        self.assertEqual(resolved['name'].value, 'copy_file')
        self.assertTrue(any(
            failure.attribute == 'DW_AT_abstract_origin'
            for failure in resolved.failures
        ))

    def test_real_attribute_values_are_forwarded(self):
        selected, _ = self._make_graph(both=False)
        selected.attributes['line'] = AttributeValue(
            name='line', form='DW_FORM_data1', value=0, raw_value=0,
            offset=8, indirection_length=0,
        )
        resolved = selected.get_inherited_attribute('line')
        self.assertEqual(resolved.form, 'DW_FORM_data1')
        self.assertEqual(resolved.offset, 8)


if __name__ == '__main__':
    unittest.main()
