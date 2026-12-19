import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from local_stack import civilian_managed_swap as s, managed_swap_control as g
from local_stack.registry import StackError

CLASSIC = s.Source('shared','stable','inkling2-mini-long',150016,'worker',False)
DAILY = s.Source('compact','new','qwen4-compact-stock',195584)


class ManagedSwapTests(unittest.TestCase):
    def test_confirmed_shared_to_compact_stops_then_checks_empty_then_starts_once(self):
        plan = s.SwapPlan(CLASSIC,s.Target(DAILY.owner,DAILY.model,DAILY.context)); life=Mock()
        sequence=[]
        with patch.object(s,'_observe', side_effect=lambda _: sequence.append('observe') or {1:CLASSIC,3:None,5:DAILY}[len(sequence)]), \
             patch.object(s,'_stop_shared',side_effect=lambda *a:sequence.append('stop')), \
             patch.object(s.compact,'check_cold_admission'), \
             patch.object(s.compact,'control',side_effect=lambda *a:sequence.append('start') or {'generation':'new'}):
            self.assertIn('Qwen4 Daily', s.execute(life,plan))
        self.assertEqual(sequence,['observe','stop','observe','start','observe'])
        life.force_stop.assert_not_called()

    def test_replacement_source_or_non_exclusive_post_stop_refuses_no_force(self):
        plan=s.SwapPlan(CLASSIC,s.Target('compact',DAILY.model,DAILY.context)); life=Mock()
        changed=s.Source('shared','stable',CLASSIC.model,CLASSIC.context,'different',False)
        for observations, calls in (([changed],0),([CLASSIC,changed],1)):
            with patch.object(s,'_observe',side_effect=observations),patch.object(s,'_stop_shared') as stop,patch.object(s.compact,'control') as start:
                with self.assertRaises(StackError): s.execute(life,plan)
                self.assertEqual(stop.call_count,calls); start.assert_not_called()
        life.force_stop.assert_not_called()

    def test_cold_refusal_explains_headroom_and_never_launches(self):
        row=dict(advisory=True,context=195584,model_started=False,passed=False,
                 available_ram_mib=7263.4,minimum_ram_mib=7547.6,free_vram_mib=15152,minimum_vram_mib=14962)
        plan=s.SwapPlan(CLASSIC,s.Target('compact',DAILY.model,DAILY.context)); life=Mock()
        import json
        with patch.object(s,'_observe',side_effect=[CLASSIC,None]),patch.object(s,'_stop_shared'), \
             patch.object(s.compact,'_command',return_value=SimpleNamespace(stdout=json.dumps(row),returncode=2)),patch.object(s.compact,'control') as start:
            with self.assertRaisesRegex(StackError,r'RAM 7,263.4/7,547.6 MiB'):
                s.execute(life,plan)
            start.assert_not_called()

    def test_compact_to_shared_binds_fresh_start_and_actual_destination(self):
        target=s.Target('shared',CLASSIC.model,150016); life=Mock()
        life.start_fresh.return_value={'generation':'stable'}
        with patch.object(s,'_observe',side_effect=[DAILY,None,CLASSIC]), patch.object(s,'_stop_compact') as stop:
            self.assertIn('Inkling Classic',s.execute(life,s.SwapPlan(DAILY,target)))
            stop.assert_called_once_with(life,DAILY)
        life.start_fresh.assert_called_once_with(CLASSIC.model,150016,direct=False)
        life.start.assert_not_called()

    def test_compact_drain_uses_exact_owner_and_waits_for_verified_exit(self):
        life=Mock(); life.clock.side_effect=[0,1,2]; life.port_probe.return_value=False
        rows=[{'generation':'new','state':'draining','owned':True},{'generation':'new','state':'stopped','owned':False}]
        with patch.object(s,'compact_status',side_effect=rows),patch.object(s,'process_exit_verified',return_value=True) as proved,patch.object(s,'listener_process',return_value=None),patch.object(s.compact,'control') as stop:
            s._stop_compact(life,DAILY)
            stop.assert_called_once_with(life,'stop',generation='new'); proved.assert_called_once_with(rows[1])

    def test_stale_resident_compare_happens_inside_gateway_admission(self):
        runtime=SimpleNamespace(state_lock=__import__('threading').RLock(),record=None,child=None,_listener_present=lambda:False)
        server=SimpleNamespace(runtime=runtime,_stop_owner=lambda:({'generation':'stable'},None,None),direct=False)
        server.stop_stack=Mock(side_effect=lambda _,before_stop:before_stop())
        with self.assertRaisesRegex(StackError,'resident changed'): g.stop_source(server,CLASSIC.gateway_body())
        def load(m,n,before_load): return before_load()
        runtime.load=Mock(side_effect=load)
        with self.assertRaisesRegex(StackError,'destination changed'):
            g.load_fresh(server,{'expected_generation':'different','model':'inkling2-mini-long','context':150016})
