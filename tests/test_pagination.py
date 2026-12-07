import pytest
from unittest.mock import patch

from pynamodb.attributes import UnicodeAttribute
from pynamodb.indexes import AllProjection, GlobalSecondaryIndex
from pynamodb.models import Model
from pynamodb.pagination import RateLimiter, ResultIterator


PATCH_METHOD = 'pynamodb.connection.Connection._make_api_call'


class ProjectionIndex(GlobalSecondaryIndex):
    class Meta:
        index_name = 'projection_idx'
        projection = AllProjection()

    email = UnicodeAttribute(hash_key=True)
    sort = UnicodeAttribute(range_key=True)


class ProjectionModel(Model):
    class Meta:
        table_name = 'ProjectionModel'

    user_name = UnicodeAttribute(hash_key=True)
    email = UnicodeAttribute()
    sort = UnicodeAttribute()
    body = UnicodeAttribute()
    projection_index = ProjectionIndex()


class MockTime():
    def __init__(self):
        self.current_time = 0.0

    def sleep(self, amount):
        self.current_time += amount

    def time(self):
        return self.current_time

    def increment_time(self, amount):
        self.current_time += amount


def test_rate_limiter_exceptions():
    with pytest.raises(ValueError):
        r = RateLimiter(0)

    with pytest.raises(ValueError):
        r = RateLimiter(-1)

    with pytest.raises(ValueError):
        r = RateLimiter(10)
        r.rate_limit = 0

    with pytest.raises(ValueError):
        r = RateLimiter(10)
        r.rate_limit = -1


def test_basic_rate_limiting():
    mock_time = MockTime()
    r = RateLimiter(0.1, mock_time)

    # 100 operations
    for i in range(0, 100):
        r.acquire()
        # Simulates an operation that takes 1 second
        mock_time.increment_time(1)
        r.consume(1)

    # Since the first acquire doesn't take time, thus we should be expecting (100-1) * 10 seconds = 990 delay
    # plus 1 for the last increment_time(1) operation
    assert mock_time.time() == 991.0


def test_basic_rate_limiting_small_increment():
    mock_time = MockTime()
    r = RateLimiter(0.1, mock_time)

    # 100 operations
    for i in range(0, 100):
        r.acquire()
        # Simulates an operation that takes 2 second
        mock_time.increment_time(2)
        r.consume(1)

    # Since the first acquire doesn't take time, thus we should be expecting (100-1) * 10 seconds = 990 delay
    # plus 2 for the last increment_time(2) operation
    assert mock_time.time() == 992.0


def test_basic_rate_limiting_large_increment():
    mock_time = MockTime()
    r = RateLimiter(0.1, mock_time)

    # 100 operations
    for i in range(0, 100):
        r.acquire()
        # Simulates an operation that takes 2 second
        mock_time.increment_time(11)
        r.consume(1)

    # The operation takes longer than the minimum wait, so rate limiting should have no effect
    assert mock_time.time() == 1100.0


def test_mid_page_last_evaluated_key_uses_real_index_keys():
    first = {
        'user_name': {'S': 'user-1'},
        'email': {'S': 'group'},
        'sort': {'S': 'one'},
        'body': {'S': 'first'},
    }
    second = {
        'user_name': {'S': 'user-2'},
        'email': {'S': 'group'},
        'sort': {'S': 'two'},
        'body': {'S': 'second'},
    }
    filtered_item = {
        'user_name': {'S': 'user-3'},
        'email': {'S': 'group'},
        'sort': {'S': 'three'},
    }

    first_page = {
        'Count': 2,
        'ScannedCount': 3,
        'Items': [first, second],
        'LastEvaluatedKey': filtered_item,
    }
    second_page = {
        'Count': 1,
        'ScannedCount': 1,
        'Items': [second],
    }

    with patch(PATCH_METHOD) as req:
        req.side_effect = [first_page, second_page]
        results = ProjectionModel.projection_index.query(
            'group', attributes_to_get=['body'], limit=1,
        )
        item = next(results)

        assert item.to_dynamodb_dict() == {'body': {'S': 'first'}}
        expected_key = {
            'user_name': first['user_name'],
            'email': first['email'],
            'sort': first['sort'],
        }
        assert results.last_evaluated_key == expected_key
        assert results.last_evaluated_key == expected_key

        params = req.call_args_list[0][0][1]
        assert set(params['ExpressionAttributeNames'].values()) == {
            'body', 'user_name', 'email', 'sort',
        }
        assert len(req.call_args_list) == 1

        continued = ProjectionModel.projection_index.query(
            'group', attributes_to_get=['body'], limit=1,
            last_evaluated_key=expected_key,
        )
        assert next(continued).to_dynamodb_dict() == {'body': {'S': 'second'}}
        assert req.call_args_list[1][0][1]['ExclusiveStartKey'] == expected_key


def test_last_evaluated_key_requires_key_evidence():
    item = {'body': {'S': 'only-projected-attribute'}}
    next_item = {'body': {'S': 'second-item'}}
    page = {
        'Count': 2,
        'ScannedCount': 2,
        'Items': [item, next_item],
        'LastEvaluatedKey': {'user_name': {'S': 'user-1'}},
    }

    def operation(*args, **kwargs):
        return page

    results = ResultIterator(
        operation,
        (),
        {'exclusive_start_key': None},
        map_fn=lambda raw_item: raw_item,
    )
    assert next(results) == item

    with pytest.raises(ValueError, match='Unable to determine a safe last evaluated key'):
        results.last_evaluated_key
