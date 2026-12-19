from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from local_stack import civilian_background as bg
from local_stack import civilian_background_dialog as ui
from local_stack.civilian_discovery import Contact

CONTACT = Contact('0123456789abcdef' * 2, 41234, 'c' * 64)
COUNTS = {'fresh_input': 41, 'actual_output': 7, 'total_tokens': 48}


class DialogTests(unittest.TestCase):
    def setUp(self):
        self.discover = self.enterContext(patch.object(ui, 'discover', return_value=CONTACT))
        self.request = self.enterContext(patch.object(ui, 'request'))
        self.show = Mock()

    def test_stop_uses_only_the_ticket_observed_before_review(self):
        ticket = [1000, 'd' * 64]
        self.request.side_effect = [('idle', ticket), ('stopping', None)]
        def read(_):
            self.request.assert_called_once_with(CONTACT, 'status')
            self.assertIn('…89abcdef: idle', self.show.call_args.args[0])
            return 'STOP'
        self.assertIn('Unload not verified', ui.resident_dialog(read=read, show=self.show))
        self.assertEqual(self.request.call_args_list, [call(CONTACT,'status'), call(CONTACT,'stop',ticket)])
        self.discover.assert_called_once()

    def test_check_is_one_fixed_call_after_literal_confirmation(self):
        ticket = [1000, 'd' * 64]
        self.request.side_effect = [('idle', ticket), ('idle', ticket), ('verified', {**COUNTS, 'private':CONTACT.key})]
        notice = ui.resident_dialog(read=lambda _: 'CHECK', show=self.show)
        self.assertIn('41 fresh input, 7 generated', notice)
        self.assertNotIn(CONTACT.key, notice)
        self.assertEqual(self.request.call_args_list, [call(CONTACT,'status'),call(CONTACT,'prepare-check'),call(CONTACT,'dsh-check',ticket)])

    def test_stale_status_is_unknown_and_errors_are_not_echoed(self):
        self.request.side_effect = OSError(CONTACT.key)
        read = Mock()
        notice = ui.resident_dialog(read=read, show=self.show)
        self.assertIn('State unknown',notice)
        self.assertNotIn(CONTACT.key,notice)
        read.assert_not_called()
        self.request.assert_called_once_with(CONTACT, 'status')

    def test_nonliteral_confirmation_does_not_request_any_action(self):
        self.request.return_value = ('idle', [1000, 'd'*64])
        self.assertEqual(ui.resident_dialog(read=lambda _: ' stop ', show=self.show), 'No resident action requested.')
        self.request.assert_called_once_with(CONTACT, 'status')

    def test_smoke_checks_and_stops_exactly_one_ready_owner(self):
        launch = bg.Launch(CONTACT.owner, 'preview', 10)
        ticket = [1000, 'd'*64]
        self.request.side_effect = [('idle', launch.digest), ('idle',ticket), ('verified',COUNTS), ('idle',ticket), ('stopping',None)]
        with patch.object(ui, 'start_background', return_value=launch) as start, \
                patch.object(ui, 'observe_launch', side_effect=[{'state':'starting'},{'state':'ready'}]), \
                patch.object(ui, 'time', SimpleNamespace(monotonic=lambda: 1, sleep=lambda _: None)):
            self.assertEqual(ui.run_confirmed_smoke({}, Path('fixture.json'), expected_digest='preview', confirmation='no')['launch'], 'not_requested')
            start.assert_not_called()
            result = ui.run_confirmed_smoke({}, Path('fixture.json'), expected_digest='preview', confirmation='LAUNCH CHECK STOP')
            start.assert_called_once()
        self.assertEqual(result, {'launch':'ready','check':'verified','counts':COUNTS,'stop':'acknowledged','unload_verified':False})
        self.assertEqual(self.request.call_args_list, [call(CONTACT,'launch-proof'),call(CONTACT,'prepare-check'),call(CONTACT,'dsh-check',ticket),call(CONTACT,'status'),call(CONTACT,'stop',ticket)])

    def test_smoke_cannot_adopt_a_different_owner(self):
        launch = bg.Launch('f'*32, 'preview', 10)
        with patch.object(ui,'start_background',return_value=launch), patch.object(ui,'observe_launch',return_value={'state':'ready'}), \
                patch.object(ui,'time',SimpleNamespace(monotonic=lambda:1)):
            result = ui.run_confirmed_smoke({}, 'fixture.json', expected_digest='preview', confirmation='LAUNCH CHECK STOP')
        self.assertEqual(result['launch'], 'identity_or_idle_not_verified')
        self.request.assert_not_called()

    def test_detached_launch_uses_base_interpreter_not_deck_venv(self):
        path = Path(__file__).resolve()
        selection = {'profile_id':'test','preset_id':'compact','selection':'explicit'}
        with patch.object(bg,'os',SimpleNamespace(name='nt')), patch.object(bg,'select'), \
                patch.object(bg,'sys',SimpleNamespace(executable='deck-venv-python',_base_executable='tested-base-python')), \
                patch.object(bg.subprocess,'Popen') as spawn:
            bg.start_background(selection,path,expected_digest=bg.digest('background-check',selection))
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0][0], 'tested-base-python')
        # Detach the console, not the host job or its termination policy.
        self.assertEqual(spawn.call_args.kwargs['creationflags'], 0x8 | 0x200)
