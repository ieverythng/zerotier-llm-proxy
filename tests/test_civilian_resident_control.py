import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace

from local_stack.civilian_discovery import Contact, discover, publish
from local_stack.civilian_resident_control import ResidentState, control_endpoint, request


class PrivateControl(unittest.TestCase):
    def test_idle_claim_is_time_and_activity_bound(self):
        now = [5.0]
        state = ResidentState(Contact.new(12345), clock=lambda:now[0])
        _, ticket = state.apply('status',None)
        with state.invocation():
            self.assertEqual(state.apply('status',None),['busy',None])
            with self.assertRaises(ValueError):state.apply('stop',ticket)
            with self.assertRaises(RuntimeError), state.invocation():pass
        with self.assertRaises(ValueError):state.apply('stop',ticket)
        _, ticket = state.apply('status',None); now[0] += 15.001
        with self.assertRaises(ValueError):state.apply('stop',ticket)
        self.assertFalse(state.stop_requested.is_set())

    def test_failed_live_guard_never_returns_idle_or_reopens_after_busy(self):
        def guard():
            if failed[0]:raise OSError('synthetic sample unavailable')
        failed=[False]
        with control_endpoint(verify=guard) as service:
            with service.invocation():
                self.assertEqual(request(service.contact),('busy',None))
                failed[0]=True
                with self.assertRaises(ValueError):request(service.contact)
                self.assertTrue(service.stop_requested.is_set())
            self.assertEqual(request(service.contact),('stopping',None))

    def test_replies_for_other_challenges_are_never_observations(self):
        from local_stack.civilian_resident_control import _signature,_wire
        from unittest.mock import patch,MagicMock
        c=Contact.new(40001);payload=[c.owner,'a'*32,'status',['idle',None]]
        response=MagicMock(status=200);response.read.return_value=_wire([payload,_signature(c,b'response',_wire(payload))])
        with patch('local_stack.civilian_resident_control.http.client.HTTPConnection') as conn:
            conn.return_value.getresponse.return_value=response
            with self.assertRaisesRegex(ValueError,'identity or reply'):request(c)

    def test_fixed_check_cannot_consume_stop_ticket_or_replay(self):
        from unittest.mock import Mock
        call = Mock(return_value={'fresh_input':40,'actual_output':7})
        with control_endpoint(check=call) as service:
            contact=service.contact
            _,stop=request(contact)
            with self.assertRaises(ValueError):request(contact,'dsh-check',stop)
            _,ticket=request(contact,'prepare-check')
            with self.assertRaises(ValueError):request(contact,'stop',ticket)
            self.assertEqual(request(contact,'dsh-check',ticket),('verified',call.return_value))
            with self.assertRaises(ValueError):request(contact,'dsh-check',ticket)
            call.assert_called_once_with()

    def test_same_port_other_generation_or_wrong_key_cannot_stop(self):
        with control_endpoint() as service:
            c=service.contact
            state,ticket=request(c);self.assertEqual(state,'idle')
            for other in (replace(c,key='a'*64),replace(c,owner='b'*32)):
                with self.assertRaises(ValueError):request(other,'stop',ticket)
            self.assertFalse(service.stop_requested.is_set())
            self.assertEqual(request(c,'stop',ticket),('stopping',None))
            with self.assertRaises(ValueError):request(c,'stop',ticket)
            with self.assertRaises(RuntimeError),service.invocation():pass

    @unittest.skipUnless(os.name=='nt','Windows current-user DPAPI')
    def test_owned_contact_is_not_published_before_ready_and_fails_on_replacement(self):
        import time
        from unittest.mock import Mock
        from local_stack.civilian_resident_control import owned_control
        e=Mock(vision=False,context=8192,chunk=512,instance_id='one',ready='READY 8192',
               info='INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda model=Qwen4-35B-A3B-Compact.strata chunk=512 images=0 spec=off loop=0')
        e.process.poll.return_value=None;e.guard.reason=None
        sample=lambda:{'at':time.time(),'ram_mib':3500,'vram_mib':1200}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)
            with self.assertRaises(RuntimeError),owned_control(path,e,lambda:{**sample(),'vram_mib':500}):pass
            self.assertFalse((path/'resident.dpapi').exists())
            with owned_control(path,e,sample) as state:
                c=discover(path);self.assertEqual(request(c)[0],'idle')
                e.instance_id='two'
                with self.assertRaises(ValueError):request(c)
                self.assertTrue(state.stop_requested.is_set())

    @unittest.skipUnless(os.name=='nt','Windows current-user DPAPI')
    def test_encrypted_discovery_refuses_damage_or_oversize(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d); c=Contact.new(1234); publish(path,c)
            record=path/'resident.dpapi'; original=record.read_bytes()
            self.assertEqual(discover(path),c);self.assertNotIn(c.key.encode(),original);self.assertNotIn(c.key,repr(c))
            for bad in (original[:20], b'a'*8193, json.dumps([c.owner,c.port,c.key]).encode()):
                record.write_bytes(bad)
                with self.assertRaises(ValueError):discover(path)

    @unittest.skipUnless(os.name=='nt','Windows current-user DPAPI')
    def test_independent_detached_owner_and_new_clients_no_engine(self):
        # The launcher exits before a second process discovers the warm test owner.
        owner_program = '''
import sys
from pathlib import Path
from local_stack.civilian_discovery import publish
from local_stack.civilian_resident_control import control_endpoint
with control_endpoint() as s:
    publish(Path(sys.argv[1]),s.contact)
    requested = s.stop_requested.wait(12)
if requested: (Path(sys.argv[1])/'closed').touch()
'''
        launcher_program = '''
import subprocess,sys
p=subprocess.Popen([sys.executable,'-B','-c',sys.argv[1],sys.argv[2]],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.DETACHED_PROCESS)
print(p.pid)
'''
        client_program = '''
from pathlib import Path
import sys,time
from local_stack.civilian_discovery import discover
from local_stack.civilian_resident_control import request
end=time.monotonic()+6
while True:
    try:c=discover(Path(sys.argv[1]));break
    except FileNotFoundError:
        if time.monotonic()>end:raise
        time.sleep(.025)
state,ticket=request(c)
print(state if sys.argv[2]=='status' else request(c,'stop',ticket)[0])
'''
        with tempfile.TemporaryDirectory() as d:
            def run(code,*args):
                return subprocess.run([sys.executable,'-B','-c',code,*args],capture_output=True,check=True,text=True,timeout=10).stdout.strip()
            pid=run(launcher_program,owner_program,d); self.assertTrue(pid.isdecimal())
            self.assertEqual(run(client_program,d,'status'),'idle')
            self.assertEqual(run(client_program,d,'stop'),'stopping')
            import time
            deadline=time.monotonic()+3
            while not (Path(d)/'closed').is_file():
                self.assertLess(time.monotonic(),deadline); time.sleep(.025)
            # The stale record alone cannot prove liveness after owner exit.
            with self.assertRaises((OSError,ValueError)):request(discover(Path(d)))
            # No signal, process kill, model admission or shared port was used.
