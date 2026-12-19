import time
import unittest
from unittest.mock import Mock

from local_stack.civilian_profiles import CATALOG, preview, read_catalog
from local_stack.civilian_switch import switch_session


class ConfirmedSwitch(unittest.TestCase):
    def setUp(self):
        self.selection=preview(read_catalog(CATALOG),'qwen4','qwen4-daily')
        self.source=dict(protocol='watson.handoff_source/v2',instance='i1',configuration_stamp='cfg',model='fixture',context=8192,route='headroom_litellm',generation='g1')
        self.life=Mock();self.life.handoff_source.return_value=self.source
        self.ticket={k:v for k,v in self.source.items() if k!='protocol'}
        self.life.stop_handoff_source.return_value={'status':'stopped','state':'stopped','running':False,'return_ticket':self.ticket}
        self.life.restore_handoff.return_value={**self.source,'generation':'g2','instance':'i2','status':'restored'}
        self.sample=lambda:{'ram_mib':4500,'vram_mib':14000,'at':time.time()}
        self.session=Mock(); self.options=dict(lifecycle=self.life,resolve=lambda:self.selection,check_files=lambda:None,
                          sample=self.sample,run_native=self.session,confirm=lambda review:True,tell=lambda _:None)

    def test_confirmed_release_then_return_even_when_native_start_fails(self):
        self.session.side_effect=RuntimeError('test startup refusal')
        with self.assertRaisesRegex(RuntimeError,'startup refusal'):switch_session(self.selection,**self.options)
        self.life.stop_handoff_source.assert_called_once_with(self.source)
        self.life.restore_handoff.assert_called_once_with(self.ticket)

    def test_refused_or_expired_review_never_releases_the_source(self):
        def cancel(text):
            for label in ('fixture','8,192','headroom_litellm','qwen4/qwen4-daily','10,000','offline','restore'):
                self.assertIn(label,text)
            return False
        self.assertEqual(switch_session(self.selection,**{**self.options,'confirm':cancel}),'cancelled')
        clock=iter([10,31]);
        with self.assertRaisesRegex(RuntimeError,'expired'):switch_session(self.selection,**self.options,clock=lambda:next(clock))
        self.life.stop_handoff_source.assert_not_called();self.session.assert_not_called();self.life.restore_handoff.assert_not_called()

    def test_changed_catalog_or_file_before_release_refuses_and_after_release_restores(self):
        targets=[self.selection,{**self.selection,'preset_id':'other'}];self.options['resolve']=Mock(side_effect=targets)
        with self.assertRaisesRegex(RuntimeError,'profile changed'):switch_session(self.selection,**self.options)
        self.life.stop_handoff_source.assert_not_called()
        self.options['resolve']=lambda:self.selection
        self.options['check_files']=Mock(side_effect=[None,None,ValueError('artifact changed')])
        with self.assertRaisesRegex(ValueError,'artifact changed'):switch_session(self.selection,**self.options)
        self.session.assert_not_called();self.life.restore_handoff.assert_called_once()

    def test_no_return_ticket_means_no_launch_or_speculative_recovery(self):
        for release in ({'status':'uncertain'}, {'status':'stopped','state':'stopped','running':False,'return_ticket':{**self.ticket,'instance':'other'}}):
            self.life.stop_handoff_source.return_value=release
            with self.assertRaisesRegex(RuntimeError,'uncertain'):switch_session(self.selection,**self.options)
        self.session.assert_not_called();self.life.restore_handoff.assert_not_called()

    def test_fresh_memory_after_release_and_verified_return_after_interrupt(self):
        ok=self.sample();bad={**ok,'vram_mib':12000}
        with self.assertRaisesRegex(RuntimeError,'minimum'):
            switch_session(self.selection,**{**self.options,'sample':Mock(side_effect=[ok,ok,bad])})
        self.session.assert_not_called();self.life.restore_handoff.assert_called_once()
        self.session.side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):switch_session(self.selection,**self.options)
        self.assertEqual(self.life.restore_handoff.call_count,2)

    def test_control_error_and_mismatched_return_are_not_reported_as_success(self):
        self.life.restore_handoff.side_effect=RuntimeError('test conflict')
        with self.assertRaisesRegex(RuntimeError,'not verified'):switch_session(self.selection,**self.options)
        self.life.restore_handoff.side_effect=None
        self.life.restore_handoff.return_value={**self.life.restore_handoff.return_value,'context':4096}
        with self.assertRaisesRegex(RuntimeError,'No verified matching'):switch_session(self.selection,**self.options)
        self.life.stop_stack.assert_not_called();self.life.start.assert_not_called()

    def test_success_calls_each_lifecycle_action_once_in_order(self):
        sequence=[]
        self.life.stop_handoff_source.side_effect=lambda *_:(sequence.append('release'),self.life.stop_handoff_source.return_value)[1]
        self.life.restore_handoff.side_effect=lambda *_:(sequence.append('return'),self.life.restore_handoff.return_value)[1]
        self.session.side_effect=lambda:sequence.append('native')
        self.assertEqual(switch_session(self.selection,**self.options),'restored')
        self.assertEqual(sequence,['release','native','return'])
