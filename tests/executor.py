from unittest.mock import Mock

import pytest
from _util import expect

from invoke import (
    Collection,
    Config,
    Context,
    ExecutionFailure,
    Executor,
    Task,
    call,
    task,
)
from invoke.executor import CallResult, ResultMap
from invoke.parser import ParserContext, ParseResult
from invoke.tasks import Call

# TODO: why does this not work as a decorator? probably relaxed's fault - but
# how?
pytestmark = pytest.mark.usefixtures("integration")


class Executor_:
    def setup_method(self):
        self.task1 = Task(Mock(return_value=7))
        self.task2 = Task(Mock(return_value=10), pre=[self.task1])
        self.task3 = Task(Mock(), pre=[self.task1])
        self.task4 = Task(Mock(return_value=15), post=[self.task1])
        self.contextualized = Task(Mock())
        coll = Collection()
        coll.add_task(self.task1, name="task1")
        coll.add_task(self.task2, name="task2")
        coll.add_task(self.task3, name="task3")
        coll.add_task(self.task4, name="task4")
        coll.add_task(self.contextualized, name="contextualized")
        self.executor = Executor(collection=coll)

    class init:
        "__init__"

        def allows_collection_and_config(self):
            coll = Collection()
            conf = Config()
            e = Executor(collection=coll, config=conf)
            assert e.collection is coll
            assert e.config is conf

        def uses_blank_config_by_default(self):
            e = Executor(collection=Collection())
            assert isinstance(e.config, Config)

        def can_grant_access_to_core_arg_parse_result(self):
            c = ParseResult([ParserContext(name="mytask")])
            e = Executor(collection=Collection(), core=c)
            assert e.core is c
            # Sanity test of real-world access/usage
            assert len(e.core) == 1
            assert e.core[0].name == "mytask"
            assert len(e.core[0].args) == 0

        def core_arg_parse_result_defaults_to_empty_ParseResult(self):
            assert Executor(collection=Collection()).core == ParseResult()

    class execute:
        def base_case(self):
            self.executor.execute("task1")
            assert self.task1.body.called

        def kwargs(self):
            k = {"foo": "bar"}
            self.executor.execute(("task1", k))
            args = self.task1.body.call_args[0]
            kwargs = self.task1.body.call_args[1]
            assert isinstance(args[0], Context)
            assert len(args) == 1
            assert kwargs["foo"] == "bar"

        def contextualized_tasks_are_given_parser_context_arg(self):
            self.executor.execute("contextualized")
            args = self.contextualized.body.call_args[0]
            assert len(args) == 1
            assert isinstance(args[0], Context)

        def default_tasks_called_when_no_tasks_specified(self):
            # NOTE: when no tasks AND no default, Program will print global
            # help. We just won't do anything at all, which is fine for now.
            task = Task(Mock("default-task"))
            coll = Collection()
            coll.add_task(task, name="mytask", default=True)
            executor = Executor(collection=coll)
            executor.execute()
            args = task.body.call_args[0]
            assert isinstance(args[0], Context)
            assert len(args) == 1

    class basic_pre_post:
        "basic pre/post task functionality"

        def pre_tasks(self):
            self.executor.execute("task2")
            assert self.task1.body.call_count == 1

        def post_tasks(self):
            self.executor.execute("task4")
            assert self.task1.body.call_count == 1

        def calls_default_to_empty_args_always(self):
            pre_body, post_body = Mock(), Mock()
            t1 = Task(pre_body)
            t2 = Task(post_body)
            t3 = Task(Mock(), pre=[t1], post=[t2])
            e = Executor(collection=Collection(t1=t1, t2=t2, t3=t3))
            e.execute(("t3", {"something": "meh"}))
            for body in (pre_body, post_body):
                args = body.call_args[0]
                assert len(args) == 1
                assert isinstance(args[0], Context)

        def _call_objs(self):
            # Setup
            pre_body, post_body = Mock(), Mock()
            t1 = Task(pre_body)
            t2 = Task(post_body)
            t3 = Task(
                Mock(),
                pre=[call(t1, 5, foo="bar")],
                post=[call(t2, 7, biz="baz")],
            )
            c = Collection(t1=t1, t2=t2, t3=t3)
            e = Executor(collection=c)
            e.execute("t3")
            # Pre-task asserts
            args, kwargs = pre_body.call_args
            assert kwargs == {"foo": "bar"}
            assert isinstance(args[0], Context)
            assert args[1] == 5
            # Post-task asserts
            args, kwargs = post_body.call_args
            assert kwargs == {"biz": "baz"}
            assert isinstance(args[0], Context)
            assert args[1] == 7

        def call_objs_play_well_with_context_args(self):
            self._call_objs()

    class deduping_and_chaining:
        def chaining_is_depth_first(self):
            expect(
                "-c depth_first deploy",
                out="""
Cleaning HTML
Cleaning .tar.gz files
Cleaned everything
Making directories
Building
Deploying
Preparing for testing
Testing
""".lstrip(),
            )

        def _expect(self, args, expected):
            expect("-c integration {}".format(args), out=expected.lstrip())

        class adjacent_hooks:
            def deduping(self):
                self._expect(
                    "biz",
                    """
foo
bar
biz
post1
post2
""",
                )

            def no_deduping(self):
                self._expect(
                    "--no-dedupe biz",
                    """
foo
foo
bar
biz
post1
post2
post2
""",
                )

        class non_adjacent_hooks:
            def deduping(self):
                self._expect(
                    "boz",
                    """
foo
bar
boz
post2
post1
""",
                )

            def no_deduping(self):
                self._expect(
                    "--no-dedupe boz",
                    """
foo
bar
foo
boz
post2
post1
post2
""",
                )

        # AKA, a (foo) (foo -> bar) scenario arising from foo + bar
        class adjacent_top_level_tasks:
            def deduping(self):
                self._expect(
                    "foo bar",
                    """
foo
bar
""",
                )

            def no_deduping(self):
                self._expect(
                    "--no-dedupe foo bar",
                    """
foo
foo
bar
""",
                )

        # AKA (foo -> bar) (foo)
        class non_adjacent_top_level_tasks:
            def deduping(self):
                self._expect(
                    "foo bar",
                    """
foo
bar
""",
                )

            def no_deduping(self):
                self._expect(
                    "--no-dedupe foo bar",
                    """
foo
foo
bar
""",
                )

        def deduping_treats_different_calls_to_same_task_differently(self):
            body = Mock()
            t1 = Task(body)
            pre = [call(t1, 5), call(t1, 7), call(t1, 5)]
            t2 = Task(Mock(), pre=pre)
            c = Collection(t1=t1, t2=t2)
            e = Executor(collection=c)
            e.execute("t2")
            # Does not call the second t1(5)
            param_list = []
            for body_call in body.call_args_list:
                assert isinstance(body_call[0][0], Context)
                param_list.append(body_call[0][1])
            assert set(param_list) == {5, 7}

    class collection_driven_config:
        "Collection-driven config concerns"

        def hands_collection_configuration_to_context(self):
            @task
            def mytask(c):
                assert c.my_key == "value"

            c = Collection(mytask)
            c.configure({"my_key": "value"})
            Executor(collection=c).execute("mytask")

        def hands_task_specific_configuration_to_context(self):
            @task
            def mytask(c):
                assert c.my_key == "value"

            @task
            def othertask(c):
                assert c.my_key == "othervalue"

            inner1 = Collection("inner1", mytask)
            inner1.configure({"my_key": "value"})
            inner2 = Collection("inner2", othertask)
            inner2.configure({"my_key": "othervalue"})
            c = Collection(inner1, inner2)
            e = Executor(collection=c)
            e.execute("inner1.mytask", "inner2.othertask")

        def subcollection_config_works_with_default_tasks(self):
            @task(default=True)
            def mytask(c):
                assert c.my_key == "value"

            # Sets up a task "known as" sub.mytask which may be called as
            # just 'sub' due to being default.
            sub = Collection("sub", mytask=mytask)
            sub.configure({"my_key": "value"})
            main = Collection(sub=sub)
            # Execute via collection default 'task' name.
            Executor(collection=main).execute("sub")

    class returns_return_value_of_specified_task:
        def base_case(self):
            assert self.executor.execute("task1") == {self.task1: 7}

        def with_pre_tasks(self):
            result = self.executor.execute("task2")
            assert result == {self.task1: 7, self.task2: 10}

        def with_post_tasks(self):
            result = self.executor.execute("task4")
            assert result == {self.task1: 7, self.task4: 15}

    class per_call_results:
        "per-request Call results instead of task-keyed overwrites"

        def setup_method(self):
            @task
            def prep(c):
                return "prep-receipt"

            @task(pre=[prep])
            def build(c, labels=None):
                return ("built", list(labels))

            self.prep = prep
            self.build = build
            coll = Collection()
            coll.add_task(prep, name="prep")
            coll.add_task(build, name="build")
            self.executor = Executor(collection=coll)

        def returns_result_map_with_one_record_per_execution(self):
            results = self.executor.execute(
                ("build", {"labels": ["a"]}),
                ("build", {"labels": ["b"]}),
            )
            assert isinstance(results, ResultMap)
            assert len(results.calls()) == 3

        def each_explicit_call_keeps_its_own_value_in_input_order(self):
            results = self.executor.execute(
                ("build", {"labels": ["a"]}),
                ("build", {"labels": ["b"]}),
            )
            first = Call(self.build, kwargs={"labels": ["a"]})
            second = Call(self.build, kwargs={"labels": ["b"]})
            assert results[first].value == ("built", ["a"])
            assert results[second].value == ("built", ["b"])
            assert [r.value for r in results.calls()] == [
                "prep-receipt",
                ("built", ["a"]),
                ("built", ["b"]),
            ]

        def records_expose_explicit_inputs(self):
            results = self.executor.execute(
                ("build", {"labels": ["a"]}),
            )
            record = results[Call(self.build, kwargs={"labels": ["a"]})]
            assert isinstance(record, CallResult)
            assert record.kwargs == {"labels": ["a"]}
            assert record.task is self.build

        def shared_pre_task_runs_once_and_links_to_same_record(self):
            results = self.executor.execute(
                ("build", {"labels": ["a"]}),
                ("build", {"labels": ["b"]}),
            )
            first = results[Call(self.build, kwargs={"labels": ["a"]})]
            second = results[Call(self.build, kwargs={"labels": ["b"]})]
            assert self.prep.times_called == 1
            assert self.build.times_called == 2
            assert first.pre and second.pre
            assert first.pre[0] is second.pre[0]
            assert first.pre[0].value == "prep-receipt"

        def task_keyed_lookup_still_returns_last_value_like_a_dict(self):
            results = self.executor.execute(
                ("build", {"labels": ["a"]}),
                ("build", {"labels": ["b"]}),
            )
            assert results[self.build] == ("built", ["b"])
            assert results == {
                self.prep: "prep-receipt",
                self.build: ("built", ["b"]),
            }
            assert self.build in results
            assert results.get(self.build) == ("built", ["b"])

        def unhashable_list_and_dict_arguments_need_no_hashing(self):
            @task
            def work(c, payload=None):
                return payload

            coll = Collection(work=work)
            results = Executor(collection=coll).execute(
                ("work", {"payload": {"x": [1, 2]}}),
                ("work", {"payload": {"x": [3, 4]}}),
            )
            first = Call(work, kwargs={"payload": {"x": [1, 2]}})
            second = Call(work, kwargs={"payload": {"x": [3, 4]}})
            assert results[first].value == {"x": [1, 2]}
            assert results[second].value == {"x": [3, 4]}
            assert len(results.calls()) == 2

        def identical_unhashable_arguments_still_dedupe(self):
            @task
            def work(c, payload=None):
                return payload

            results = Executor(collection=Collection(work=work)).execute(
                ("work", {"payload": {"x": [1]}}),
                ("work", {"payload": {"x": [1]}}),
            )
            assert work.times_called == 1
            assert len(results.calls()) == 1

    class post_task_linking:
        def post_tasks_are_linked_even_though_they_run_after_parent(self):
            @task
            def post_task(c):
                return "post"

            @task(post=[post_task])
            def main_task(c):
                return "main"

            results = Executor(
                collection=Collection(post_task=post_task, main_task=main_task)
            ).execute("main_task")
            record = results[Call(main_task)]
            assert record.value == "main"
            assert [r.value for r in record.post] == ["post"]

    class failure_reporting:
        def setup_method(self):
            @task
            def good(c):
                return "good-result"

            @task
            def boom(c):
                raise RuntimeError("kaboom")

            @task
            def later(c):
                return "later-result"

            self.good = good
            self.boom = boom
            self.later = later
            coll = Collection()
            coll.add_task(good, name="good")
            coll.add_task(boom, name="boom")
            coll.add_task(later, name="later")
            self.executor = Executor(collection=coll)

        def raises_execution_failure_wrapping_original(self):
            with pytest.raises(ExecutionFailure) as info:
                self.executor.execute("boom")
            assert isinstance(info.value.original, RuntimeError)

        def keeps_previously_readable_results(self):
            with pytest.raises(ExecutionFailure) as info:
                self.executor.execute("good", "boom", "later")
            assert info.value.results[self.good] == "good-result"

        def lists_explicit_calls_that_never_ran(self):
            with pytest.raises(ExecutionFailure) as info:
                self.executor.execute("good", "boom", "later")
            not_run = [call.called_as for call in info.value.not_run]
            assert not_run == ["boom", "later"]

        def failing_pre_task_marks_parent_as_not_run(self):
            @task
            def bad_pre(c):
                raise ValueError("pre-boom")

            @task(pre=[bad_pre])
            def needs_pre(c):
                return "nope"

            coll = Collection(bad_pre=bad_pre, needs_pre=needs_pre)
            with pytest.raises(ExecutionFailure) as info:
                Executor(collection=coll).execute("needs_pre")
            assert [c.called_as for c in info.value.not_run] == [
                "needs_pre"
            ]

    class aliased_calls:
        def separate_positions_dedupe_to_one_real_execution(self):
            @task(aliases=["alt"])
            def solo(c, v=None):
                return ("solo", v)

            coll = Collection()
            coll.add_task(solo, name="solo")
            results = Executor(collection=coll).execute(
                ("solo", {"v": 1}),
                ("alt", {"v": 1}),
            )
            assert solo.times_called == 1
            assert len(results.calls()) == 1
            primary = Call(solo, called_as="solo", kwargs={"v": 1})
            aliased = Call(solo, called_as="alt", kwargs={"v": 1})
            assert results[primary] is results[aliased]

    class autoprinting:
        def defaults_to_off_and_no_output(self):
            expect("-c autoprint nope", out="")

        def prints_return_value_to_stdout_when_on(self):
            expect("-c autoprint yup", out="It's alive!\n")

        def prints_return_value_to_stdout_when_on_and_in_collection(self):
            expect("-c autoprint sub.yup", out="It's alive!\n")

        def does_not_fire_on_pre_tasks(self):
            expect("-c autoprint pre-check", out="")

        def does_not_fire_on_post_tasks(self):
            expect("-c autoprint post-check", out="")

    class inter_task_context_and_config_sharing:
        def context_is_new_but_config_is_same(self):
            @task
            def task1(c):
                return c

            @task
            def task2(c):
                return c

            coll = Collection(task1, task2)
            ret = Executor(collection=coll).execute("task1", "task2")
            c1 = ret[task1]
            c2 = ret[task2]
            assert c1 is not c2
            # TODO: eventually we may want to change this again, as long as the
            # effective values within the config are still matching...? Ehh
            assert c1.config is c2.config

        def new_config_data_is_preserved_between_tasks(self):
            @task
            def task1(c):
                c.foo = "bar"
                # NOTE: returned for test inspection, not as mechanism of
                # sharing data!
                return c

            @task
            def task2(c):
                return c

            coll = Collection(task1, task2)
            ret = Executor(collection=coll).execute("task1", "task2")
            c2 = ret[task2]
            assert "foo" in c2.config
            assert c2.foo == "bar"

        def config_mutation_is_preserved_between_tasks(self):
            @task
            def task1(c):
                c.config.run.echo = True
                # NOTE: returned for test inspection, not as mechanism of
                # sharing data!
                return c

            @task
            def task2(c):
                return c

            coll = Collection(task1, task2)
            ret = Executor(collection=coll).execute("task1", "task2")
            c2 = ret[task2]
            assert c2.config.run.echo is True

        def config_deletion_is_preserved_between_tasks(self):
            @task
            def task1(c):
                del c.config.run.echo
                # NOTE: returned for test inspection, not as mechanism of
                # sharing data!
                return c

            @task
            def task2(c):
                return c

            coll = Collection(task1, task2)
            ret = Executor(collection=coll).execute("task1", "task2")
            c2 = ret[task2]
            assert "echo" not in c2.config.run
