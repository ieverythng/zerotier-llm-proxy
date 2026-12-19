import io
import unittest
from datetime import datetime, timezone

from rich.console import Console
from local_stack.civilian_deck import RelayDeck, time_ruler
from local_stack.civilian_monitor import ruled_trace
from local_stack.civilian_profiles import CATALOG, read_catalog


class ChartGrid(unittest.TestCase):
    def test_empty_grid_snapshot_has_no_trace_style(self):
        rows = list(ruled_trace([None] * 20, 8, 'bright_cyan'))
        self.assertEqual([r.plain for r in rows], [
            '┊ ┊ ┊ ·┊·┊' if i in (0, 2, 4, 6, 7) else '┊ ┊ ┊  ┊ ┊'
            for i in range(8)
        ])
        self.assertEqual({span.style.color.name for row in rows for span in row.spans}, {'grey42'})
        self.assertEqual(time_ruler(20, 60)[:4], '−60s')
        self.assertTrue(time_ruler(20, 60).endswith('now'))

    def test_synthetic_focus_at_operator_widths(self):
        d = RelayDeck(read_catalog(CATALOG)); t = datetime(2026,1,1,tzinfo=timezone.utc)
        d.observe_host((t,dict(gpu_utilization_percent=50)),t)
        d.gpu_measure='compute'; d.graph_focus=True; d.graph_metric='gpu'; d.graph_mode='raw'
        for w in (70,100):
            c=Console(file=io.StringIO(),width=w,height=24,color_system=None)
            c.print(d.render(w,t,24)); lines=c.file.getvalue().splitlines()
            self.assertLessEqual(len(lines),24); self.assertTrue(all(len(line)<=w for line in lines))
            self.assertIn('compute',lines[1]); self.assertIn('raw',lines[0]); self.assertIn('−20s',lines[-2]); self.assertIn('now',lines[-2]); self.assertIn('100│',lines[2]); self.assertIn('  0│',lines[-3])
