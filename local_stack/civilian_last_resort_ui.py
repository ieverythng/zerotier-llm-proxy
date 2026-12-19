"""Display-only confirmation seam for backend-owned, generation-bound overrides.

The caller must normalize a fresh, verified backend capability observation into
Target or return None for unknown/unsupported. This module never dispatches an
operation or claims an outcome; the backend must independently compare the same
exact target again, and the caller must verify closure before saying 'stopped'.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Target:
    owner: str
    generation: str
    action: str
    request_id: str | None = None
    poly_epoch: str | None = None

    def valid(self):
        if self.owner not in ('compact','shared') or self.action not in ('abort','force-stop'):
            return False
        pattern = (r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}' if self.owner == 'compact' else r'[0-9a-f]{48}')
        if not isinstance(self.generation,str) or not re.fullmatch(pattern,self.generation):
            return False
        if self.poly_epoch is not None and (self.owner!='shared' or self.action!='abort'
                or not isinstance(self.poly_epoch,str) or not re.fullmatch('[0-9a-f]{16}',self.poly_epoch)):
            return False
        if self.action == 'force-stop':
            return self.request_id is None
        request = r'chatcmpl-[A-Za-z0-9_-]{1,80}' if self.owner == 'compact' else r'req-[0-9]{1,20}'
        return isinstance(self.request_id,str) and re.fullmatch(request,self.request_id) is not None


def review(target, observe, *, read=input, tell=print):
    """Return only the unchanged exact target after one explicit typed confirmation."""
    if not isinstance(target,Target) or not target.valid() or observe() != target:
        return None
    action = 'ABORT' if target.action == 'abort' else 'FORCE STOP'
    tell(f'Last resort: {action} for {target.owner} generation {target.generation}.')
    if target.request_id:
        tell(f'Exact active request: {target.request_id}.')
        if target.owner == 'shared':
            tell('Abort unloads the worker and blocks new requests. After the handler exits, use S to stop the stack before restarting.')
    tell('May terminate the shared native worker and interrupt inference. Queued work is not retried. No automatic restart or fallback.')
    try:
        if read(f'Type {action} to confirm this exact target (Enter cancels): ').strip().upper() != action or observe() != target:
            return None
    except (EOFError,KeyboardInterrupt):
        return None
    return target
