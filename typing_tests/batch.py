from __future__ import annotations

from typing_extensions import assert_type


def test_resumable_batch_write() -> None:
    from pynamodb.attributes import UnicodeAttribute
    from pynamodb.batch import BatchWriteState, ResumableBatchWrite
    from pynamodb.models import Model

    class MyModel(Model):
        class Meta:
            table_name = 'MyModel'

        my_attr = UnicodeAttribute(hash_key=True)

    batch = MyModel.resumable_batch_write()
    assert_type(batch, ResumableBatchWrite[MyModel])
    assert_type(batch.state, BatchWriteState[MyModel])
    assert_type(batch.commit(), BatchWriteState[MyModel])
    assert_type(batch.resubmit(), BatchWriteState[MyModel])

    resumed = ResumableBatchWrite.from_state(MyModel, batch.state)
    assert_type(resumed, ResumableBatchWrite[MyModel])
