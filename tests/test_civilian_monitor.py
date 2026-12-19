import io
import unittest
from datetime import datetime, timedelta, timezone
from rich.console import Console

from local_stack.civilian_deck import RelayDeck
from local_stack.civilian_monitor import _rasterize, ruled_trace
from local_stack.civilian_profiles import CATALOG, read_catalog
from local_stack.resource_history import trace_rows


class FineMonitor(unittest.TestCase):
    def test_subcell_samples_and_gaps_are_distinct(self):
        rows = trace_rows([100,None,None,None,None,0],2)
        self.assertEqual(len(rows),2); self.assertTrue(all(len(r)==3 for r in rows))
        self.assertEqual(rows[0],chr(0x2801)+'  '); self.assertEqual(rows[1],'  '+chr(0x2880))
        # Two independent time positions in a single cell, not a filled area under the curve.
        self.assertEqual(trace_rows([100,100],2),(chr(0x2809),' '))

    def test_steep_line_uses_both_subcells_and_fill_reaches_only_downward(self):
        trace, fill = _rasterize([100, 0], 2)
        self.assertEqual(trace, [[71], [184]])  # one continuous, descending riser
        self.assertEqual(fill, [[70], [71]])  # no right-half fill under a true zero
        self.assertEqual(_rasterize([0, 100], 2)[0], [[184], [71]])

    def test_a_missing_half_cell_has_neither_line_nor_area_pixels(self):
        trace, fill = _rasterize([100, None, None, 0], 2)
        self.assertEqual(trace, [[1, 0], [0, 128]])
        self.assertEqual(fill, [[70, 0], [71, 0]])
        trace, fill = _rasterize([100, None, 100], 2)
        self.assertTrue(all(not cell & 184 for row in trace + fill for cell in row))

    def test_grid_only_gaps_and_muted_area_do_not_masquerade_as_signal(self):
        chart = list(ruled_trace([100] * 16 + [None] * 4, 5, 'bright_cyan'))
        self.assertEqual(chart[0].plain[:8], '⠉' * 8)
        self.assertEqual(chart[-1].plain[:8], '⣿' * 8)
        self.assertNotRegex(chart[-1].plain[8:], r'[\u2801-\u28ff]')
        self.assertTrue(chart[0].spans[0].style.bold)
        self.assertEqual(chart[0].spans[0].style.color.name, 'bright_cyan')
        self.assertFalse(chart[-1].spans[0].style.bold)
        self.assertEqual(chart[-1].spans[0].style.bgcolor.name, '#163139')
        self.assertEqual(chart[-1].spans[0].style.color, chart[-1].spans[0].style.bgcolor)
        self.assertTrue(all(span.style.bgcolor is None for span in chart[-1].spans[1:]))

    def test_single_metric_mode_reserves_vertical_pixels_and_draws_guides_to_axis(self):
        from local_stack.civilian_deck import time_ruler
        self.assertIn('┴', time_ruler(20))
        self.assertIn('─', time_ruler(20))
        deck = RelayDeck(read_catalog(CATALOG))
        deck.key('g')
        deck.key('4')
        self.assertEqual(deck.graph_metric, 'vram')
        deck.key('0')
        self.assertIsNone(deck.graph_metric)

    def test_overview_retains_footer_at_small_and_medium_terminal_sizes(self):
        deck=RelayDeck(read_catalog(CATALOG));stamp=datetime.now(timezone.utc)
        for w,h in ((40,16),(80,24),(108,32),(160,40)):
            out=io.StringIO();console=Console(file=out,width=w,height=h,color_system=None)
            console.print(deck.render(w,stamp,h));lines=out.getvalue().splitlines();self.assertLessEqual(len(lines),h)
            self.assertIn('G graphs',lines[-1]);self.assertIn('Served model',out.getvalue())
        deck.key('t');self.assertEqual(deck.graph_mode,'raw')
        deck.key('g');deck.key('t');self.assertEqual(deck.graph_mode,'smooth')

    def test_focus_render_shades_confirmed_runs_but_not_across_offline_gap(self):
        deck = RelayDeck(read_catalog(CATALOG))
        deck.graph_focus = True
        deck.graph_metric = 'gpu'
        deck.graph_mode = 'raw'
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for second in range(21):
            stamp = start + timedelta(seconds=second)
            if 8 <= second <= 11:
                deck.history.observe({}, connected=False, now=stamp)
            else:
                deck.observe_host((stamp, {'gpu_utilization_percent': 60}), stamp)

        out = io.StringIO()
        Console(file=out, width=100, height=24, color_system=None).print(deck.render(100, stamp, 24))
        baseline = next(row[4:] for row in out.getvalue().splitlines() if row.startswith('  0│'))
        width = len(baseline)
        self.assertIn('⣿⣿', baseline[width // 10:width // 4])
        self.assertNotRegex(baseline[width * 45 // 100:width * 55 // 100], r'[\u2801-\u28ff]')
        self.assertIn('⣿⣿', baseline[width * 3 // 4:width * 9 // 10])

    def test_focus_zoom_keeps_route_clock_and_admission_independent(self):
        deck=RelayDeck(read_catalog(CATALOG));stamp=datetime.now(timezone.utc)
        deck.observe(dict(state='stopped',owned=False,running=False,busy=False,occupied_ports=[]),stamp,graph=False)
        sample=dict(total_ram_gib=16,available_ram_gib=5,total_vram_mib=16384,free_vram_mib=14000,
                    cpu_utilization_percent=25,gpu_utilization_percent=3)
        for i in range(32):
            at=stamp+timedelta(seconds=i/4);deck.observe_host((at,sample),at)
        self.assertEqual(deck.poll_started,stamp);self.assertIsNone(deck.system_sample)
        deck.key('g');self.assertTrue(deck.graph_focus)
        self.assertIsNone(deck.key('enter',at));self.assertIsNone(deck.pending)
        for span in (20,60,120):
            self.assertEqual(deck.history.window_seconds,span)
            for w,h in [(40,16),(80,24),(120,32),(160,48)]:
                out=io.StringIO();console=Console(file=out,width=w,height=h,color_system=None)
                console.print(deck.render(w,at,h));lines=out.getvalue().splitlines();self.assertLessEqual(len(lines),h)
                self.assertTrue(all(len(line)<=w for line in lines));self.assertIn('G return',lines[0]);self.assertRegex(out.getvalue(),r'[\u2801-\u28ff]');self.assertNotIn('█',out.getvalue())
            deck.key('z')
        deck.key('g');deck.key('enter',at);self.assertIsNone(deck.pending)
