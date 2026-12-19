"""Relay Deck keyboard operators; never contact a live Watson stack."""
import io
import tempfile
import threading
import unittest
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sys import modules
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rich.console import Console

from local_stack.civilian_deck import RelayDeck
from local_stack.civilian_profiles import CATALOG, read_json


class OperatorKeys(unittest.TestCase):
    now = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
    generation = 'a' * 48

    def setUp(self):
        self.deck = RelayDeck(read_json(CATALOG))
        self.shared = {
            'state':'running', 'running':True, 'owned':True,
            'generation':self.generation, 'busy':True,
            'gateway_status':{
                'supervisor_generation':self.generation, 'active_model':'inkling2-mini-long',
                'model_ready':True, 'context':150016, 'busy':True,
                'override':{'available':True, 'active_request_id':'req-9', 'abort_unloads_native':True},
            },
        }

    def screen(self, now=None):
        stream = io.StringIO()
        console = Console(file=stream, width=120, color_system=None)
        console.print(self.deck.render(120, now or self.now))
        return stream.getvalue()

    def test_force_stop_key_tracks_resident_classic_when_compact_highlighted(self):
        self.deck.observe(self.shared, self.now)
        self.deck.key('down', self.now)
        self.assertEqual(self.deck.selection['preset_id'], 'compact-stock-managed')
        self.assertEqual(self.deck.key('f', self.now), 'last-resort-force-stop')
        self.assertIn('F review force-stop', self.screen())

    def terminal(self, keys, answer, swap=None, *, dispatch=None, status=None):
        from local_stack.civilian_deck import show
        keyboard = SimpleNamespace(read=lambda: next(keys), cooked=nullcontext)
        live = Mock()
        feed = SimpleNamespace(drain=tuple)
        console = Mock(is_terminal=True, size=SimpleNamespace(width=120, height=28))
        with tempfile.TemporaryDirectory() as folder, ExitStack() as context:
            for target, replacement in (
                ('local_stack.civilian_deck.sys.stdin', SimpleNamespace(isatty=lambda: True)),
                ('local_stack.civilian_deck.poll', lambda *a, **k: ((status() if status else self.shared), datetime.now(timezone.utc), None)),
                ('local_stack.tui.KeyReader', lambda: nullcontext(keyboard)),
                ('local_stack.civilian_telemetry.HostFeed', lambda: nullcontext(feed)),
                ('rich.live.Live', lambda **k: nullcontext(live)),
                ('builtins.input', answer),
            ):
                context.enter_context(patch(target, replacement))
            if swap is not None:
                context.enter_context(patch.dict(modules, {'local_stack.civilian_managed_swap':swap}))
            if dispatch is not None:
                context.enter_context(patch('local_stack.civilian_deck.dispatch_last_resort', dispatch))
            show(self.deck, SimpleNamespace(runtime_root=Path(folder)), console)
        return console

    def test_enter_confirms_exact_source_target_once_and_starts_off_ui_thread(self):
        self.deck.observe(self.shared, datetime.now(timezone.utc))
        self.deck.key('down')
        proposal = SimpleNamespace(describe=lambda: 'Inkling Classic · 150,016 → Qwen4 Daily · 195,584', already_serving=False)
        prompts = []
        started, allow_finish = threading.Event(), threading.Event()
        ui_thread = threading.get_ident()
        caller = []
        dispatched = []

        def answer(prompt):
            prompts.append(prompt)
            self.assertFalse(started.is_set())
            return 'y'

        def execute(lifecycle, plan):
            caller.append(threading.get_ident())
            dispatched.append(plan)
            started.set()
            allow_finish.wait(2)
            return 'Qwen4 Daily verified ready.'

        def keys():
            yield 'enter'
            ready = started.wait(1)
            allow_finish.set()
            self.assertTrue(ready, 'Enter did not schedule the confirmed swap')
            yield 'q'

        observe = Mock(return_value=proposal)
        self.terminal(keys(), answer, SimpleNamespace(observe=observe, execute=execute, SwapRefused=ValueError))
        self.assertEqual(len(prompts), 1)
        self.assertIn('Inkling Classic · 150,016 → Qwen4 Daily · 195,584', prompts[0])
        self.assertEqual(dispatched, [proposal])
        self.assertNotEqual(caller, [ui_thread])
        self.assertEqual(observe.call_args[0][1]['context_positions'], 195584)

    def test_force_review_dispatches_shared_generation_not_highlighted_compact(self):
        self.deck.observe(self.shared, datetime.now(timezone.utc))
        self.deck.key('down')
        fired = threading.Event()
        targets = []
        prompts = []

        def dispatch(lifecycle, target):
            targets.append(target)
            fired.set()
            return 'Selected Watson generation verified stopped.'

        def keys():
            yield 'f'
            self.assertTrue(fired.wait(1), 'F did not dispatch the confirmed owner')
            yield 'q'

        def answer(prompt):
            prompts.append(prompt)
            return 'FORCE STOP'

        console = self.terminal(keys(), answer, dispatch=dispatch)
        self.assertEqual(len(prompts), 1)
        self.assertEqual([(t.owner, t.generation, t.action) for t in targets], [('shared', self.generation, 'force-stop')])
        self.assertTrue(any(self.generation in call.args[0] for call in console.print.call_args_list))

    def test_changed_request_after_confirmation_does_not_dispatch_abort(self):
        self.deck.observe(self.shared, datetime.now(timezone.utc))
        self.deck.key('down')
        dispatch = Mock()
        status = self.shared

        def answer(prompt):
            nonlocal status
            gw = self.shared['gateway_status']
            status = {**self.shared, 'gateway_status':{**gw, 'override':{**gw['override'], 'active_request_id':'req-10'}}}
            return 'ABORT'

        self.terminal(iter(('x','q')), answer, dispatch=dispatch, status=lambda: status)
        dispatch.assert_not_called()
        self.assertIn('target changed', self.deck.notice)

    def test_abort_fails_closed_on_conflicting_or_stale_ownership(self):
        self.deck.observe(self.shared, self.now)
        self.deck.key('down', self.now)
        self.assertEqual(self.deck.key('x', self.now), 'last-resort-abort')
        self.assertIsNone(self.deck.key('x', self.now + timedelta(seconds=7)))
        self.deck.observe({**self.shared, 'direct_listener_unverified':True}, self.now)
        self.assertIsNone(self.deck.key('x', self.now))
        self.assertIsNone(self.deck.key('f', self.now))
        self.assertNotIn('X review abort', self.screen())

    def test_enter_on_classic_uses_selected_context_and_decline_never_dispatches(self):
        self.deck.observe(self.shared, datetime.now(timezone.utc))
        for key in ('c',*'200192','enter'):
            self.deck.key(key)
        proposal = SimpleNamespace(describe=lambda: 'Inkling Classic · 150,016 → Inkling Classic · 200,192', already_serving=False)
        observe = Mock(return_value=proposal)
        execute = Mock()
        answer = Mock(return_value='')
        self.terminal(iter(('enter','q')), answer, SimpleNamespace(observe=observe, execute=execute))
        self.assertEqual(observe.call_args[0][1]['context_positions'], 200192)
        answer.assert_called_once()
        self.assertIn('Inkling Classic · 150,016 → Inkling Classic · 200,192', answer.call_args[0][0])
        execute.assert_not_called()
        self.assertIn('cancelled', self.deck.notice)
