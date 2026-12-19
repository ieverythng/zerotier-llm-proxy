import socket
import unittest
from email.message import Message
from local_stack.inkling_wait_http import client_gone, retry_key
from local_stack.registry import StackError

class EdgeTests(unittest.TestCase):
    def test_ready_and_cancel_no_input_consumed(self):
        a,b=socket.socketpair()
        with a,b:
            self.assertFalse(client_gone(a));b.sendall(b'x')
            self.assertTrue(client_gone(a));self.assertEqual(a.recv(1),b'x')
            b.shutdown(socket.SHUT_WR);self.assertTrue(client_gone(a))

    def test_no_fabricated_retry_key(self):
        h=Message();self.assertIsNone(retry_key(h));h['X-Watson-Retry-Key']='A'*32
        self.assertEqual(retry_key(h),'A'*32);h['X-Watson-Retry-Key']='B'*32
        with self.assertRaises(StackError):retry_key(h)
