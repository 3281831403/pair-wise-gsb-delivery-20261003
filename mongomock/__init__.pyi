from typing import Any, Callable, Literal, Sequence, Tuple, Union
from unittest import mock

from bson.objectid import ObjectId as ObjectId
from pymongo import MongoClient as MongoClient
from pymongo.collection import Collection as Collection
from pymongo.database import Database as Database
from pymongo.errors import (
    CollectionInvalid as CollectionInvalid,
    DuplicateKeyError as DuplicateKeyError,
    InvalidName as InvalidName,
    OperationFailure as OperationFailure,
)

def patch(
    servers: Union[str, Tuple[str, int], Sequence[Union[str, Tuple[str, int]]]] = ...,
    on_new: Literal['error', 'create', 'timeout', 'pymongo'] = ...,
) -> mock._patch: ...

_FeatureName = Literal['collation', 'session']

def ignore_feature(feature: _FeatureName) -> None: ...
def warn_on_feature(feature: _FeatureName) -> None: ...

SERVER_VERSION: str = ...

class GroupCommitError(Exception):
    @property
    def details(self) -> dict: ...

class GroupCommitResult:
    @property
    def collection_name(self) -> str: ...
    @property
    def journal_name(self) -> str: ...
    @property
    def group_results(self) -> list[dict]: ...
    @property
    def bulk_api_result(self) -> dict: ...
    @property
    def committed_groups(self) -> list[dict]: ...
    @property
    def skipped_groups(self) -> list[dict]: ...
    @property
    def aborted_groups(self) -> list[dict]: ...
    @property
    def acknowledged(self) -> bool: ...
    def group(self, group_id: str) -> dict: ...
