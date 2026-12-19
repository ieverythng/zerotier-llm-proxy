import unittest
from unittest.mock import Mock

from local_stack.civilian_last_resort_ui import Target, review


class LastResortReview(unittest.TestCase):
    def test_one_typed_action_returns_only_the_frozen_target(self):
        target=Target('shared','a'*48,'abort','req-123')
        read=Mock(side_effect=['ABORT'])
        observe=Mock(return_value=target); tell=Mock()
        self.assertIs(review(target,observe,read=read,tell=tell),target)
        self.assertEqual(observe.call_count,2)
        read.assert_called_once()
        warnings=' '.join(c.args[0] for c in tell.call_args_list)
        for value in (target.generation,target.request_id,'Queued work is not retried'):
            self.assertIn(value,warnings)

    def test_unknown_owner_or_changed_request_never_returns_intent(self):
        target=Target('compact','aaaaaaaa-bbbb-4444-8888-cccccccccccc','abort','chatcmpl-demo')
        read=Mock(return_value='ABORT')
        self.assertIsNone(review(target,lambda:None,read=read,tell=Mock()))
        read.assert_not_called()
        observe=Mock(side_effect=[target,Target(target.owner,target.generation,target.action,'chatcmpl-new')])
        self.assertIsNone(review(target,observe,read=read,tell=Mock()))
        read.assert_called_once()

    def test_force_stop_cancels_on_bad_phrase_or_changed_generation(self):
        target=Target('shared','a'*48,'force-stop')
        self.assertIsNone(review(target,lambda:target,read=Mock(return_value='STOP'),tell=Mock()))
        observation=Mock(side_effect=[target,Target('shared','b'*48,'force-stop')])
        self.assertIsNone(review(target,observation,read=Mock(return_value='FORCE STOP'),tell=Mock()))
        self.assertIsNone(review(target,lambda:target,read=Mock(side_effect=EOFError),tell=Mock()))
