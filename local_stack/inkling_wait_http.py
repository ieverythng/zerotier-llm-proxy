"""HTTP edge for opted-in Inkling requests; never consume bytes or invent retry keys."""
import select
from .registry import StackError


def retry_key(headers):
    fields = headers.get_all('X-Watson-Retry-Key') or []
    if len(fields) > 1:
        raise StackError('Duplicate X-Watson-Retry-Key header.', 400)
    return fields[0] if fields else None


def client_gone(sock):
    """After the full request body: FIN, reset, or pipelined extra data preclude waiting.

    This handler closes streaming connections, so it never consumes or services
    pipelined requests. Only use on the plaintext local HTTP client connection.
    """
    readable, _, exceptional = select.select([sock], [], [sock], 0)
    return bool(readable or exceptional)
