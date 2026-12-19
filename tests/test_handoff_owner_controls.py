"""Pure handoff gateway fixtures. No sockets, process inspection, or owner files."""
from pathlib import Path
from threading import Lock, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from local_stack.gateway import GatewayServer
from local_stack.handoff_source import HandoffSource
from local_stack.registry import StackError


def fixture(*, native=False, empty=False):
    runtime = SimpleNamespace(state_lock=RLock(), lock=Lock(), admission_state='open',
        supervisor_generation='fixture-old', registry_path=Path('fixture-registry').resolve(), backend_port=18081)
    worker = {'created':'fixture-time','executable':'fixture-worker'}
    model = {'id':'fixture-model','engine':'strata-poly.exe' if native else 'llama-server.exe'}
    if native:
        model['backend_kind'] = 'polystrata-loopback'
    runtime.record = None if empty else {'pid':77,'identity':worker,'model':model['id'],
        'ready':True,'context':8192,'profile':model.copy()}
    runtime.child = None if empty else Mock(pid=77, poll=Mock(return_value=None))
    runtime.identify = Mock(return_value=worker)
    runtime.find_model = Mock(return_value=model)
    runtime._context = Mock(return_value=8192)
    runtime.acquire = Mock()
    runtime.release = Mock()
    runtime._start = Mock()
    runtime._listener_present = Mock(return_value=False)
    runtime.shutdown_stack = Mock()
    gateway = object.__new__(GatewayServer)
    gateway.runtime = runtime
    gateway.direct = False
    gateway.control_key = 'fixture-control-not-a-secret'
    gateway.inkling_wait = Mock()
    gateway.handoff = HandoffSource(clock=lambda:7)
    owner = {'generation':'fixture-old','direct':False,'registry_path':str(runtime.registry_path),
             'pid':70,'identity':{'created':'fixture'},'handoff_return_protocol':1}
    gateway._stop_owner = Mock(return_value=(owner, {'pid':71}, 'fixture-stop-key'))
    return gateway, runtime, owner, worker


class HandoffOwnerControls(unittest.TestCase):
    def test_abort_invalidates_waiters_only_after_the_request_lease_was_accepted(self):
        gateway,runtime,_,_=fixture()
        runtime.force_override=Mock(side_effect=StackError('Selected inference is no longer active.',409))
        with self.assertRaisesRegex(StackError,'no longer active'):
            gateway.abort_inference('fixture-old','req-1')
        gateway.inkling_wait.invalidate.assert_not_called()
        def accepted(generation,verify_owner,**kw):
            gateway.inkling_wait.invalidate.assert_not_called()
            self.assertEqual(kw['request_id'],'req-2')
            runtime.admission_state='aborted'
            return {'status':'aborted'}
        runtime.force_override.side_effect=accepted
        self.assertEqual(gateway.abort_inference('fixture-old','req-2'),{'status':'aborted'})
        gateway.inkling_wait.invalidate.assert_called_once()

    def test_deck_stop_leaves_waiters_alone_on_changed_source_or_new_traffic(self):
        from local_stack.managed_swap_control import stop_source
        from local_stack.request_flow import RequestFlow
        gateway,runtime,_,_=fixture(empty=True)
        gateway.request_flow=RequestFlow('fixture-old')
        source=dict(generation='fixture-old',model=None,context=None,instance=None,direct=False)
        runtime.shutdown_stack.side_effect=lambda submit,*,before_stop:before_stop()
        with self.assertRaises(StackError): stop_source(gateway,dict(source,instance='changed'))
        gateway.inkling_wait.invalidate.assert_not_called()
        gateway.request_flow.begin('inference')
        with self.assertRaisesRegex(StackError,'pending'): stop_source(gateway,source)
        gateway.inkling_wait.invalidate.assert_not_called()

    @patch('local_stack.gateway.handoff_return.configuration_stamp', return_value='fixture-stamp')
    def test_return_source_requires_actual_llama_child_listener(self, stamp):
        gateway, runtime, _, worker = fixture()
        with patch('local_stack.gateway.listener_process',return_value={'pid':78,'identity':worker}):
            with self.assertRaisesRegex(StackError,'does not own its listener'):
                gateway.handoff_source()
        stamp.assert_not_called()
        with patch('local_stack.gateway.listener_process',return_value={'pid':77,'identity':worker}):
            source=gateway.handoff_source()
        self.assertEqual(source['model'],'fixture-model')
        self.assertEqual(source['configuration_stamp'],'fixture-stamp')
        self.assertEqual(source['generation'],'fixture-old')

    def test_polystrata_never_enters_legacy_return_and_does_not_invalidate(self):
        gateway, runtime, _, _ = fixture(native=True)
        with self.assertRaisesRegex(StackError,'does not support guarded handoff'):
            gateway.handoff_source()
        with self.assertRaisesRegex(StackError,'does not support guarded handoff'):
            gateway.stop_handoff_source({'generation':'fixture-old'})
        gateway.inkling_wait.invalidate.assert_not_called()
        runtime.shutdown_stack.assert_not_called()

    @patch('local_stack.gateway.handoff_return.configuration_stamp', return_value='fixture-stamp')
    def test_guarded_stop_rechecks_exact_source_under_shutdown(self, _):
        gateway, runtime, _, worker = fixture()
        with patch('local_stack.gateway.listener_process',return_value={'pid':77,'identity':worker}):
            source=gateway.handoff_source()
            with self.assertRaises(StackError):
                gateway.stop_handoff_source({**source,'seal':'0'*64})
            gateway.inkling_wait.invalidate.assert_not_called()
            runtime.shutdown_stack.assert_not_called()
            def changed(_submit, *, before_stop):
                runtime.record['context']=16384
                before_stop()
                self.fail('Changed source unexpectedly approved')
            runtime.shutdown_stack.side_effect=changed
            with self.assertRaisesRegex(StackError,'source no longer matches'):
                gateway.stop_handoff_source(source)
        gateway.inkling_wait.invalidate.assert_not_called()
        runtime.shutdown_stack.assert_called_once()

    @patch('local_stack.gateway.handoff_return.configuration_stamp', return_value='fixture-stamp')
    def test_exact_stop_invalidates_after_comparison_and_issues_ticket(self, _):
        gateway, runtime, _, worker = fixture()
        def exact(_submit, *, before_stop):
            gateway.inkling_wait.invalidate.assert_not_called()
            before_stop()
            gateway.inkling_wait.invalidate.assert_called_once()
            return {'status':'stopping','generation':'fixture-old'}
        runtime.shutdown_stack.side_effect=exact
        with patch('local_stack.gateway.listener_process',return_value={'pid':77,'identity':worker}):
            source=gateway.handoff_source()
            result=gateway.stop_handoff_source(source)
        self.assertEqual(result['released_instance'],source['instance'])
        self.assertEqual(result['return_ticket']['generation'],source['generation'])

    @patch('local_stack.gateway.handoff_return.consume')
    @patch('local_stack.gateway.handoff_return.verify_ticket')
    def test_return_refuses_unknown_successor_or_existing_listener(self, verify, consume):
        gateway, runtime, owner, _ = fixture(empty=True)
        ticket={'generation':'fixture-old','return_id':'a'*32,'route':'headroom_litellm'}
        with self.assertRaisesRegex(StackError,'expected new return supervisor'):
            gateway.restore_handoff(ticket,'fixture-new')
        owner.update(generation='fixture-new',return_id=ticket['return_id'],released_generation='fixture-old')
        runtime.supervisor_generation='fixture-new'
        runtime._listener_present.return_value=True
        with self.assertRaisesRegex(StackError,'empty backend'):
            gateway.restore_handoff(ticket,'fixture-new')
        self.assertEqual(verify.call_count,2)
        self.assertEqual(runtime.release.call_count,2)
        consume.assert_not_called(); runtime._start.assert_not_called()

    @patch('local_stack.gateway.handoff_return.consume')
    @patch('local_stack.gateway.handoff_return.verify_ticket')
    @patch('local_stack.gateway.handoff_return.configuration_stamp', return_value='fixture-stamp')
    def test_return_calls_one_guarded_start_without_configuring(self, stamp, verify, consume):
        gateway, runtime, owner, _ = fixture(empty=True)
        runtime.state_dir = Path('fixture-do-not-read')
        ticket={'generation':'fixture-old','return_id':'a'*32,'route':'headroom_litellm',
                'model':'fixture-model','context':8192,'configuration_stamp':'fixture-stamp','instance':'old'}
        owner.update(generation='fixture-new',return_id=ticket['return_id'],released_generation='fixture-old')
        runtime.supervisor_generation='fixture-new'
        runtime._check_health=Mock(); runtime._backend_idle=Mock()
        runtime._start.side_effect=lambda *a, **k:setattr(runtime,'record',{'pid':77,'identity':{'created':'fixture'}})
        gateway._handoff_resident=Mock(return_value={**ticket,'generation':'fixture-new','instance':'new'})
        result=gateway.restore_handoff(ticket,'fixture-new')
        self.assertEqual((result['status'],result['instance']),('restored','new'))
        consume.assert_called_once_with(runtime.state_dir,ticket['return_id'])
        runtime._start.assert_called_once_with(runtime.find_model.return_value,8192,return_guard=True)
        runtime.release.assert_called_once()
