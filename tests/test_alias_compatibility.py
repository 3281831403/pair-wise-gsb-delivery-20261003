"""
Tests for opt-in canonical/legacy attribute alias compatibility.

All scenarios use small botocore-style raw records and mocked update calls;
no DynamoDB local or network service is required.
"""

from unittest.mock import patch

import pytest

from pynamodb.attributes import UnicodeAttribute
from pynamodb.constants import ATTRIBUTES
from pynamodb.expressions.update import Update
from pynamodb.models import Model


PATCH_MAKE_API_CALL = 'pynamodb.connection.Connection._make_api_call'


class AliasModel(Model):
    class Meta:
        table_name = 'AliasModel'

    item_id = UnicodeAttribute(hash_key=True, attr_name='id')
    display_name = UnicodeAttribute(
        attr_name='displayName',
        aliases=['legacy_name'],
        null=True,
    )
    sibling = UnicodeAttribute(null=True)


class MetaAliasModel(Model):
    class Meta:
        table_name = 'MetaAliasModel'
        attribute_aliases = {'title': ['old_title']}

    item_id = UnicodeAttribute(hash_key=True, attr_name='id')
    title = UnicodeAttribute(attr_name='new_title', null=True)


class PlainModel(Model):
    class Meta:
        table_name = 'PlainModel'

    item_id = UnicodeAttribute(hash_key=True, attr_name='id')
    name = UnicodeAttribute()


OLD_ONLY_RECORD = {
    'id': {'S': 'item-1'},
    'legacy_name': {'S': '历史名称'},
    'unprocessed_field': {'S': '保留的内部数据'},
}

BOTH_WITH_EXPLICIT_NULL_CANONICAL = {
    'id': {'S': 'item-2'},
    'displayName': {'NULL': True},
    'legacy_name': {'S': '历史名称 2'},
    'sibling': {'S': '兄弟字段'},
}

BOTH_WITH_EMPTY_STRING_CANONICAL = {
    'id': {'S': 'item-2b'},
    'displayName': {'S': ''},
    'legacy_name': {'S': '历史名称 2b'},
}

PROJECTED_OLD_ONLY_RECORD = {
    'id': {'S': 'item-3'},
    'legacy_name': {'S': '投影旧名'},
}


def test_old_alias_only_reads_original_value_and_records_source():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)

    assert item.display_name == '历史名称'
    source = item.get_attribute_source('display_name')
    assert source is not None
    assert source.selected_name == 'legacy_name'
    assert source.canonical_name == 'displayName'
    assert source.selection == 'legacy_alias'
    assert source.status == 'selected'
    assert source.from_alias is True
    assert source.from_canonical is False
    assert source.present_names == ('legacy_name',)
    assert source.complete is True

    report = item.compatibility_report()
    assert report['projection_active'] is False
    assert report['observed_names'] == ['id', 'legacy_name', 'unprocessed_field']
    assert report['unmapped_names'] == ['unprocessed_field']
    assert item.raw_data['legacy_name'] == {'S': '历史名称'}
    assert set(item.alias_sources) == {'display_name'}
    assert item.get_alias_source('display_name') is source
    assert item.get_alias_source('item_id') is None
    assert item.alias_report() == report

    serialized = item.serialize(null_check=False)
    assert serialized == {
        'id': {'S': 'item-1'},
        'displayName': {'S': '历史名称'},
    }


def test_both_names_keep_explicit_canonical_null_without_fallback():
    item = AliasModel.from_raw_data(BOTH_WITH_EXPLICIT_NULL_CANONICAL)

    assert item.display_name is None
    source = item.get_attribute_source('display_name')
    assert source is not None
    assert source.selected_name == 'displayName'
    assert source.selection == 'canonical'
    assert source.status == 'explicit_null'
    assert source.explicit_empty is True
    assert source.from_canonical is True
    assert source.present_names == ('displayName', 'legacy_name')
    assert source.complete is True


def test_both_names_keep_explicit_empty_string_canonical():
    item = AliasModel.from_raw_data(BOTH_WITH_EMPTY_STRING_CANONICAL)

    assert item.display_name == ''
    source = item.get_attribute_source('display_name')
    assert source.selected_name == 'displayName'
    assert source.selection == 'canonical'
    assert source.status == 'explicit_empty'
    assert source.explicit_empty is True


def test_projection_only_old_name_reports_incomplete_canonical_scope():
    item = AliasModel.from_raw_data(
        PROJECTED_OLD_ONLY_RECORD,
        projection=['legacy_name'],
    )

    assert item.display_name == '投影旧名'
    source = item.get_attribute_source('display_name')
    assert source is not None
    assert source.selected_name == 'legacy_name'
    assert source.selection == 'legacy_alias'
    assert source.projection_active is True
    assert source.requested_projection == ('legacy_name',)
    assert source.requested_root_names == ('legacy_name',)
    assert source.observed_names == ('id', 'legacy_name')
    assert source.canonical_requested is False
    assert source.canonical_observed is False
    assert source.complete is False
    assert source.reason == 'canonical_not_observed_in_projection'

    report = item.compatibility_report()
    assert report['projection_active'] is True
    assert report['requested_root_names'] == ['legacy_name']
    assert report['observed_names'] == ['id', 'legacy_name']
    assert report['sources']['display_name']['complete'] is False


def test_meta_declared_aliases_are_supported():
    item = MetaAliasModel.from_raw_data({
        'id': {'S': 'meta-1'},
        'old_title': {'S': 'Meta 旧标题'},
    })

    assert item.title == 'Meta 旧标题'
    source = item.get_attribute_source('title')
    assert source is not None
    assert source.selected_name == 'old_title'
    assert source.selection == 'legacy_alias'


def test_model_get_projection_threads_read_scope_into_diagnostics():
    with patch(PATCH_MAKE_API_CALL, return_value={'Item': PROJECTED_OLD_ONLY_RECORD}) as mock_api_call:
        item = AliasModel.get('item-3', attributes_to_get=['legacy_name'])

    operation, kwargs = mock_api_call.call_args.args
    assert operation == 'GetItem'
    assert kwargs['ProjectionExpression'] == '#0'
    assert kwargs['ExpressionAttributeNames'] == {'#0': 'legacy_name'}

    source = item.get_attribute_source('display_name')
    assert source is not None
    assert source.selected_name == 'legacy_name'
    assert source.projection_active is True
    assert source.complete is False
    assert source.reason == 'canonical_not_observed_in_projection'


def test_models_without_aliases_keep_original_behavior():
    item = PlainModel.from_raw_data({'id': {'S': 'plain-1'}, 'name': {'S': '普通'}})

    assert item.name == '普通'
    source = item.get_attribute_source('name')
    assert source is not None
    assert source.candidate_names == ('name',)
    assert source.selected_name == 'name'
    assert source.selection == 'canonical'
    assert source.complete is True
    assert item.serialize() == {'id': {'S': 'plain-1'}, 'name': {'S': '普通'}}


def test_canonical_write_plan_selects_new_name_and_preserves_raw_fields():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)
    plan = item.alias_write_plan()

    assert plan.write_names == ('displayName',)
    assert plan.remove_names == ()
    assert len(plan.actions) == 1

    placeholders: dict = {}
    values: dict = {}
    expression = Update(*plan.actions).serialize(placeholders, values)
    assert expression == 'SET #0 = :0'
    assert placeholders == {'displayName': '#0'}
    assert values == {':0': {'S': '历史名称'}}

    merged = plan.merge_raw_record(item.raw_data)
    assert merged['displayName'] == {'S': '历史名称'}
    assert merged['legacy_name'] == {'S': '历史名称'}
    assert merged['unprocessed_field'] == {'S': '保留的内部数据'}


def test_write_policies_choose_source_or_dual_names():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)

    source_plan = item.alias_write_plan(policy='source')
    assert source_plan.write_names == ('legacy_name',)

    dual_plan = item.alias_write_plan(policy='dual')
    assert dual_plan.write_names == ('displayName', 'legacy_name')

    with pytest.raises(ValueError, match='Unknown alias write policy'):
        item.alias_write_plan(policy='invalid')


def test_explicit_legacy_removal_is_a_separate_verifiable_action():
    action = AliasModel.remove_alias_action('legacy_name')
    placeholders: dict = {}
    values: dict = {}
    expression = Update(action).serialize(placeholders, values)

    assert expression == 'REMOVE #0'
    assert placeholders == {'legacy_name': '#0'}
    assert values == {}

    attribute_action = AliasModel.display_name.remove_alias('legacy_name')
    assert attribute_action == action

    with pytest.raises(ValueError, match='does not declare compatible alias'):
        AliasModel.display_name.remove_alias('not_declared')


def test_model_update_can_remove_one_alias_without_other_actions():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)
    response_item = {'id': {'S': 'item-1'}}

    with patch(PATCH_MAKE_API_CALL, return_value={ATTRIBUTES: response_item}) as mock_api_call:
        item.remove_compatible_alias('legacy_name')

    operation, kwargs = mock_api_call.call_args.args
    assert operation == 'UpdateItem'
    assert kwargs['TableName'] == 'AliasModel'
    assert kwargs['Key'] == {'id': {'S': 'item-1'}}
    assert kwargs['UpdateExpression'] == 'REMOVE #0'
    assert kwargs['ExpressionAttributeNames'] == {'#0': 'legacy_name'}
    assert 'ExpressionAttributeValues' not in kwargs


def test_canonical_migration_update_targets_only_canonical_and_keeps_siblings():
    record = {
        'id': {'S': 'item-4'},
        'legacy_name': {'S': '迁移值'},
        'sibling': {'S': '未投影兄弟字段'},
        'untracked': {'S': '未建模内部数据'},
    }
    item = AliasModel.from_raw_data(record)
    actions = item.alias_update_actions()

    updated_response = {
        'id': {'S': 'item-4'},
        'displayName': {'S': '迁移值'},
        'legacy_name': {'S': '迁移值'},
        'sibling': {'S': '未投影兄弟字段'},
        'untracked': {'S': '未建模内部数据'},
    }

    with patch(PATCH_MAKE_API_CALL, return_value={ATTRIBUTES: updated_response}) as mock_api_call:
        item.update(actions)

    kwargs = mock_api_call.call_args.args[1]
    assert kwargs['UpdateExpression'] == 'SET #0 = :0'
    assert kwargs['ExpressionAttributeNames'] == {'#0': 'displayName'}
    assert kwargs['ExpressionAttributeValues'] == {':0': {'S': '迁移值'}}
    assert 'legacy_name' not in kwargs['ExpressionAttributeNames'].values()

    assert item.display_name == '迁移值'
    assert item.sibling == '未投影兄弟字段'
    assert item.raw_data['sibling'] == {'S': '未投影兄弟字段'}
    assert item.raw_data['untracked'] == {'S': '未建模内部数据'}


def test_bundled_removal_plan_can_rewrite_and_remove_legacy_name():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)
    plan = item.alias_write_plan(remove_legacy_aliases=True)

    assert plan.write_names == ('displayName',)
    assert plan.remove_names == ('legacy_name',)
    merged = plan.merge_raw_record(item.raw_data)
    assert 'displayName' in merged
    assert 'legacy_name' not in merged
    assert merged['unprocessed_field'] == {'S': '保留的内部数据'}


def test_projected_read_migration_keeps_unprojected_sibling_state():
    item = AliasModel.from_raw_data(
        PROJECTED_OLD_ONLY_RECORD,
        projection=['legacy_name'],
    )
    actions = item.alias_update_actions()
    updated_response = {
        'id': {'S': 'item-3'},
        'displayName': {'S': '投影旧名'},
        'legacy_name': {'S': '投影旧名'},
        'sibling': {'S': '已有兄弟状态'},
    }

    with patch(PATCH_MAKE_API_CALL, return_value={ATTRIBUTES: updated_response}) as mock_api_call:
        item.update(actions)

    kwargs = mock_api_call.call_args.args[1]
    assert kwargs['UpdateExpression'] == 'SET #0 = :0'
    assert kwargs['ExpressionAttributeNames'] == {'#0': 'displayName'}
    assert kwargs['ExpressionAttributeValues'] == {':0': {'S': '投影旧名'}}
    assert item.sibling == '已有兄弟状态'
    assert item.raw_data['sibling'] == {'S': '已有兄弟状态'}


def test_explicit_remove_names_must_be_declared_aliases():
    item = AliasModel.from_raw_data(OLD_ONLY_RECORD)
    with pytest.raises(ValueError, match='No declared compatible alias'):
        item.alias_write_plan(remove_names=['unknown_old_name'])
