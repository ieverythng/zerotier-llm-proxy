"""One host-scoped measured cold RAM floor; leave the legacy policy as the fallback."""
import hashlib
import json
from pathlib import Path

EVIDENCE=Path(__file__).with_name('managed_compact_ram_evidence.json')
PIN='b5564f89db91b7ebb493821ce1d17b4f9728b654b3b10986e4cf4375d064d9b3'
QUALIFIED_CONTEXT=195584
QUALIFIED_RAM_MIB=7464


def cold_floor(context, host):
    if context!=QUALIFIED_CONTEXT:
        return None
    try:
        with EVIDENCE.open('rb') as stream:
            raw=stream.read(16*1024+1)
        if len(raw)>16*1024 or hashlib.sha256(raw).hexdigest()!=PIN:
            return None
        row=json.loads(raw)
        if (row['host']==host and row['qualified'] is True and row['context']==context
                and row['suggested_cold_ram_floor_mib']==QUALIFIED_RAM_MIB and row['minimum_vram_mib']==14962
                and row['live_ram_mib']==1536 and row['live_vram_mib']==896):
            return QUALIFIED_RAM_MIB
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return None
