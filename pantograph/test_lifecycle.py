import copy
import gc
import unittest

from .message import (
    StaleGoalStateError,
    ReleasedGoalStateError,
    TacticFailure,
)
from .server import Server


class FakeGoalServer:
    """
    Small deterministic stand-in for the Lean REPL.
    """

    def __init__(self):
        self.next_id = 0
        self.deleted = []

    async def run_async(self, command, payload):
        if command == 'goal.start':
            state_id = self.next_id
            self.next_id += 1
            return {'stateId': state_id, 'root': f'_goal.{state_id}'}
        if command == 'goal.tactic':
            if payload.get('tactic') == 'bad':
                return {
                    'messages': [{
                        'severity': 'error',
                        'pos': {'line': 0, 'column': 0},
                        'kind': '[anonymous]',
                        'data': 'tactic failed',
                    }],
                }
            state_id = self.next_id
            self.next_id += 1
            return {
                'nextStateId': state_id,
                'goals': [],
                'messages': [],
                'hasSorry': False,
                'hasUnsafe': False,
            }
        if command == 'goal.delete':
            self.deleted.extend(payload['stateIds'])
            return {}
        raise AssertionError(f'Unexpected command {command}')


class TestGoalStateLifecycle(unittest.TestCase):

    def setUp(self):
        self.server = Server(_sync_init=False)
        self.fake = FakeGoalServer()
        self.server.run_async = self.fake.run_async
        # A truthy process marker enables amortized automatic collection in
        # run_async without starting a real Lean process.
        self.server.proc = object()

    def tearDown(self):
        self.server.proc = None

    def test_alias_keeps_shared_checkpoint_alive(self):
        state = self.server.goal_start('True')
        alias = copy.copy(state)
        self.assertEqual(state.state_id, alias.state_id)
        self.assertEqual(len(self.server.to_remove_goal_states), 0)

        del state
        gc.collect()
        self.assertEqual(alias.status, 'live')
        self.assertEqual(self.server.goal_status(alias), 'live')
        self.assertEqual(len(self.server.to_remove_goal_states), 0)

        next_state = self.server.goal_tactic(alias, 'good')
        self.assertTrue(next_state.is_solved)

    def test_last_reference_has_explicit_lifecycle(self):
        state = self.server.goal_start('True')
        state_id = state.state_id
        del state
        gc.collect()
        self.assertEqual(self.server.goal_status(state_id), 'released')
        self.server.gc()
        self.assertEqual(self.server.goal_status(state_id), 'deleted')
        self.assertEqual(self.server.goal_state_count(), 0)

    def test_stale_generation_cannot_be_rebound(self):
        old = self.server.goal_start('True')
        manager = self.server.to_remove_goal_states
        manager.invalidate()
        self.fake.next_id = 0
        new = self.server.goal_start('False')
        self.assertEqual(old.state_id, new.state_id)
        self.assertEqual(self.server.goal_status(old), 'stale')
        self.assertEqual(self.server.goal_status(new), 'live')
        with self.assertRaises(StaleGoalStateError):
            self.server.goal_root(old)

    def test_failed_tactic_keeps_state_usable(self):
        state = self.server.goal_start('True')
        with self.assertRaises(TacticFailure):
            self.server.goal_tactic(state, 'bad')
        self.assertEqual(state.status, 'live')
        next_state = self.server.goal_tactic(state, 'good')
        self.assertTrue(next_state.is_solved)

    def test_many_released_states_are_bounded(self):
        state_ids = []
        max_pending = 0
        max_storage = 0
        for _ in range(200):
            state = self.server.goal_start('True')
            state_ids.append(state.state_id)
            del state
            gc.collect()
            if len(self.server.to_remove_goal_states) >= 32:
                self.server.gc()
            max_pending = max(
                max_pending, len(self.server.to_remove_goal_states))
            max_storage = max(max_storage, self.server.goal_state_storage_size)
        self.server.gc()
        self.assertLessEqual(max_pending, self.server.gc_threshold)
        self.assertLessEqual(max_storage, 1024 + self.server.gc_threshold)
        self.assertEqual(len(self.server.to_remove_goal_states), 0)
        for state_id in state_ids:
            self.assertEqual(self.server.goal_status(state_id), 'deleted')


if __name__ == '__main__':
    unittest.main()
