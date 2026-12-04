"""
Tests for guaranteed resource-scope cleanup (`.Scope`).

These tests are intentionally standalone (no pytest-relaxed or termios
dependency) so they also run on Windows. Each task body appends one record to
a shared log, letting assertions verify the exact call ordering.
"""

import pytest

from invoke import Collection, Executor, Task, call
from invoke.exceptions import ScopeFailure, TaskError
from invoke.tasks import Scope


def _make(name, log, fail=False):
    def body(c):
        log.append(name)
        if fail:
            raise RuntimeError("{} boom".format(name))

    return Task(body, name=name)


def _executor(**tasks):
    collection = Collection()
    for name, task_obj in tasks.items():
        collection.add_task(task_obj, name=name)
    return Executor(collection=collection)


def test_acquires_then_releases_around_body_and_post():
    log = []
    acquire = _make("acquire", log)
    release = _make("release", log)
    post = _make("post", log)
    body = _make("body", log)
    body.scopes = [Scope(acquire, release, name="S")]
    body.post = [post]
    executor = _executor(
        acquire=acquire, release=release, post=post, body=body
    )
    executor.execute("body")
    assert log == ["acquire", "body", "post", "release"]


def test_release_runs_after_body_failure():
    log = []
    acquire = _make("acquire", log)
    release = _make("release", log)
    body = _make("body", log, fail=True)
    body.scopes = [Scope(acquire, release, name="S")]
    executor = _executor(acquire=acquire, release=release, body=body)
    with pytest.raises(ScopeFailure) as info:
        executor.execute("body")
    failure = info.value
    assert isinstance(failure.primary, TaskError)
    assert failure.primary.phase == "body"
    assert failure.primary.task is body
    assert log == ["acquire", "body", "release"]


def test_release_runs_after_post_failure():
    log = []
    acquire = _make("acquire", log)
    release = _make("release", log)
    post = _make("post", log, fail=True)
    body = _make("body", log)
    body.scopes = [Scope(acquire, release, name="S")]
    body.post = [post]
    executor = _executor(
        acquire=acquire, release=release, post=post, body=body
    )
    with pytest.raises(ScopeFailure) as info:
        executor.execute("body")
    failure = info.value
    assert failure.primary.phase == "post"
    assert failure.primary.task is post
    assert log == ["acquire", "body", "post", "release"]


def test_unstarted_second_scope_runs_only_when_its_task_runs():
    log = []
    p_acquire = _make("P.prepare", log)
    p_release = _make("P.release", log)
    q_acquire = _make("Q.prepare", log)
    q_release = _make("Q.release", log)
    main = _make("main", log, fail=True)
    other = _make("other", log)
    main.scopes = [Scope(p_acquire, p_release, name="P")]
    other.scopes = [Scope(q_acquire, q_release, name="Q")]
    executor = _executor(
        main=main,
        other=other,
        p_acquire=p_acquire,
        p_release=p_release,
        q_acquire=q_acquire,
        q_release=q_release,
    )
    with pytest.raises(ScopeFailure):
        executor.execute("main", "other")
    assert "Q.prepare" in log
    assert "Q.release" in log
    assert log.index("main") < log.index("Q.prepare")


def test_every_release_runs_even_when_one_fails():
    log = []
    acquire = _make("acquire", log)
    release_one = _make("rel1", log, fail=True)
    release_two = _make("rel2", log)
    body = _make("body", log, fail=True)
    scope = Scope(acquire, [release_one, release_two], name="S")
    body.scopes = [scope]
    executor = _executor(
        acquire=acquire, rel1=release_one, rel2=release_two, body=body
    )
    with pytest.raises(ScopeFailure) as info:
        executor.execute("body")
    failure = info.value
    # Originating body failure and the independent cleanup failure coexist.
    assert failure.primary.task is body
    assert len(failure.cleanup_failures) == 1
    failed_scope, failed_call, cause = failure.cleanup_failures[0]
    assert failed_scope is scope
    assert failed_call.task is release_one
    assert isinstance(cause, RuntimeError)
    assert [entry for entry in log if entry.startswith("rel")] == [
        "rel1",
        "rel2",
    ]
    assert len(failure.causes) == 2


def test_failed_acquisition_skips_consumer_and_runs_no_release():
    log = []
    acquire = _make("acquire", log, fail=True)
    release = _make("release", log)
    body = _make("body", log)
    body.scopes = [Scope(acquire, release, name="S")]
    untouched = _make("untouched", log)
    executor = _executor(
        acquire=acquire, release=release, body=body, untouched=untouched
    )
    with pytest.raises(ScopeFailure) as info:
        executor.execute("body", "untouched")
    failure = info.value
    assert failure.primary.phase == "acquire"
    assert failure.cleanup_failures == []
    assert "body" not in log
    assert "release" not in log
    assert log == ["acquire", "untouched"]


def test_shared_scope_releases_once_after_last_consumer():
    log = []
    acquire = _make("shared.prepare", log)
    release = _make("shared.release", log)
    scope = Scope(acquire, release, name="shared")
    branch_one = _make("branch1", log)
    branch_two = _make("branch2", log)
    branch_one.scopes = [scope]
    branch_two.scopes = [scope]
    executor = _executor(
        branch1=branch_one,
        branch2=branch_two,
        acquire=acquire,
        release=release,
    )
    executor.execute("branch1", "branch2")
    assert log == [
        "shared.prepare",
        "branch1",
        "branch2",
        "shared.release",
    ]
    assert log.count("shared.prepare") == 1
    assert log.count("shared.release") == 1


def test_scope_in_shared_pre_task_spans_all_consumers():
    log = []
    acquire = _make("acquire", log)
    release = _make("release", log)
    scope = Scope(acquire, release, name="S")
    setup = _make("setup", log)
    setup.scopes = [scope]
    branch_one = _make("branch1", log)
    branch_two = _make("branch2", log)
    branch_one.pre = [setup]
    branch_two.pre = [setup]
    executor = _executor(
        setup=setup,
        branch1=branch_one,
        branch2=branch_two,
        acquire=acquire,
        release=release,
    )
    executor.execute("branch1", "branch2")
    assert log == ["acquire", "setup", "branch1", "branch2", "release"]


def test_nested_scopes_release_in_lifo_order():
    log = []
    outer_acquire = _make("a1", log)
    outer_release = _make("r1", log)
    inner_acquire = _make("a2", log)
    inner_release = _make("r2", log)
    outer = Scope(outer_acquire, outer_release, name="outer")
    inner = Scope(inner_acquire, inner_release, name="inner")
    body = _make("work", log)
    body.scopes = [outer, inner]
    executor = _executor(
        work=body,
        a1=outer_acquire,
        r1=outer_release,
        a2=inner_acquire,
        r2=inner_release,
    )
    executor.execute("work")
    assert log == ["a1", "a2", "work", "r2", "r1"]


def test_failures_without_scopes_propagate_unchanged():
    log = []
    body = _make("boom", log, fail=True)
    executor = _executor(boom=body)
    with pytest.raises(RuntimeError):
        executor.execute("boom")


def test_scope_accepts_calls_and_bare_callables():
    log = []
    acquire = _make("acquire", log)
    def release_body(c, tag=None):
        log.append(("release", tag))

    release = Task(release_body, name="release")
    scope = Scope(acquire.body, [call(release, "tag")])
    assert scope.name == "body"
    body = _make("body", log)
    body.scopes = [scope]
    executor = _executor(acquire=acquire, release=release, body=body)
    executor.execute("body")
    assert log == ["acquire", "body", ("release", "tag")]
