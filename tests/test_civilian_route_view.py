import io
import unittest

from rich.cells import cell_len
from rich.console import Console

from local_stack.civilian_route_view import render_route_view, render_served_model_banner


def printed(view, width):
    output = io.StringIO()
    Console(file=output, width=width, color_system=None).print(view)
    return output.getvalue()


def rendered(backend, width, observations=None):
    return printed(render_route_view(backend, width=width, **(observations or {})), width)


class CivilianRouteViewTests(unittest.TestCase):
    def test_wide_actual_route_drawn_once_and_matching_selection_omitted(self):
        screen = rendered('llama.cpp', 100, dict(observed_shared_route='headroom_litellm', shared_route_fresh_verified=True))
        self.assertEqual(screen.splitlines()[0], '[Gateway] → [Headroom] → [LiteLLM] → [llama.cpp]')
        self.assertNotIn('Selected', screen)
        self.assertIn('No activity telemetry', screen)

    def test_narrow_wrap_never_substitutes_picker_for_actual(self):
        for width in (12, 28):
            screen = rendered('strata-native', width, dict(observed_shared_route='headroom_litellm', shared_route_fresh_verified=True))
            self.assertTrue(all(cell_len(line) <= width for line in screen.splitlines()))
            for block in ('[Gateway]', '[Headroom]', '[LiteLLM]', '[llama.cpp]'):
                self.assertIn(block, screen)
            self.assertNotIn('[Console]', screen)
        self.assertIn('Selected route preview: Compact stdio', rendered('strata-native', 100, dict(
            observed_shared_route='direct', shared_route_fresh_verified=True)))

    def test_missing_or_unrecognized_observed_mode_does_not_draw_proxies(self):
        for info in ({}, dict(observed_shared_route='direct'), dict(observed_shared_route='simulated', shared_route_fresh_verified=True)):
            screen = rendered('llama.cpp', 100, info)
            self.assertNotIn('[Gateway]', screen)
            self.assertIn('route unverified', screen)
        direct = rendered('llama.cpp', 100, dict(observed_shared_route='direct', shared_route_fresh_verified=True))
        self.assertEqual(direct.splitlines()[0], '[Gateway] → [llama.cpp]')

    def test_shared_activity_pulses_gateway_only_and_requires_fresh_route(self):
        flow = {'nodes': {'gateway': {'source':'observed', 'state':'active'}, 'litellm': {'source':'observed', 'state':'active'}}}
        info = dict(observed_shared_route='headroom_litellm', shared_flow=flow)
        self.assertNotIn('Active', rendered('llama.cpp', 100, info))
        info.update(shared_route_fresh_verified=True)
        for phase, dot in enumerate(('○', '●')):
            screen = rendered('llama.cpp', 100, {**info, 'activity_phase':phase})
            self.assertIn(f'[Gateway {dot}] → [Headroom] → [LiteLLM] → [llama.cpp]', screen)
            self.assertEqual(screen.count(dot), 1)
        flow['nodes']['gateway']['state'] = 'idle'
        self.assertIn('Idle · gateway', rendered('llama.cpp', 100, info))

    def test_balanced_active_idle_recent_and_ready_have_distinct_plain_labels(self):
        info = dict(balanced_ready=True, actual_backend='balanced-loopback')
        flow = dict(active=True, native_active=False, completed=2, last_done_s=1)
        text = rendered('llama.cpp', 110, {**info, 'balanced_flow':flow})
        self.assertIn('[API ○] → [Headroom] → [LiteLLM] → [Strata]', text)
        self.assertIn('Selected route preview: Shared GGUF', text)
        text = rendered('balanced-loopback', 110, {**info, 'balanced_flow':{**flow, 'native_active':True}})
        self.assertIn('[Strata ○]', text)
        self.assertIn('Active · native request', text)
        flow['active'] = False
        text = rendered('balanced-loopback', 110, {**info, 'balanced_flow':flow})
        self.assertIn('Idle · recent completed traversal', text)
        self.assertNotIn('○', text)
        flow['last_done_s'] = 4
        self.assertIn('Verified ready owner · idle', rendered('balanced-loopback', 110, {**info, 'balanced_flow':flow}))
        self.assertIn('no activity telemetry', rendered('balanced-loopback', 110, info))
        self.assertIn('no activity telemetry', rendered('balanced-loopback', 110, {**info, 'balanced_flow':{**flow, 'last_done_s':float('nan')}}))
        self.assertIn('Offline / owner not verified', rendered('balanced-loopback', 110, {'balanced_flow':flow}))

    def test_verified_off_does_not_draw_a_live_route_and_stdio_has_no_telemetry(self):
        self.assertIn('Off · no served route', rendered('strata-native', 100, {'actual_backend':'off'}))
        self.assertNotIn('[Console]', rendered('strata-native', 100, {'actual_backend':'off'}))
        self.assertIn('Stdio · route activity telemetry unsupported', rendered('strata-native', 100, {'actual_backend':'strata-native'}))

    def test_verified_model_has_a_bordered_headline_above_context_detail(self):
        for width in (28, 100):
            with self.subTest(width=width):
                screen = printed(render_served_model_banner(model_id="inkling2-mini-long", context=150016,
                                                            state="running", fresh_verified=True, busy=True), width)
                self.assertIn("Served model", screen.splitlines()[0])
                self.assertIn(screen.splitlines()[0][0], ("╭", "┌", "+"))
                self.assertIn("inkling2-mini-long", screen.splitlines()[1])
                self.assertIn("150,016 context", " ".join(screen.replace("│", " ").split()))
                self.assertIn("busy", screen)
                self.assertTrue(all(cell_len(line) <= width for line in screen.splitlines()))

    def test_unknown_and_stopped_banner_do_not_echo_previous_model(self):
        for state, verified, label in (("running", False, "Unknown"), ("stopped", False, "Unknown"),
                                       ("stopped", True, "Stopped")):
            with self.subTest(state=state, verified=verified):
                screen = printed(render_served_model_banner(model_id="previous-model", context=8192, state=state,
                                                            fresh_verified=verified), 60)
                self.assertIn(label, screen)
                self.assertNotIn("previous-model", screen)
                self.assertNotIn("8,192", screen)

    def test_banner_never_renders_an_unrecognized_identity_or_capacity(self):
        screen = printed(render_served_model_banner(model_id="[markup]", state="running", fresh_verified=True), 60)
        self.assertIn("Unknown", screen)
        self.assertNotIn("markup", screen)
        screen = printed(render_served_model_banner(model_id="valid", state="running", fresh_verified=True,
                                                    context=True), 60)
        self.assertIn("context unknown", screen)
        self.assertIn("slot unknown", screen)

    def test_unknown_selection_is_not_echoed_or_assigned_a_route(self):
        screen = rendered("[bold]unknown[/bold]", 100)
        self.assertIn('No verified served route', screen)
        self.assertNotIn("[bold]", screen)
        self.assertNotIn(":4141", screen)
