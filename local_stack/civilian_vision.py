"""Fixed left/right color discrimination. Only the two generated trays are measurement inputs."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import struct
import uuid
import zlib
from collections import defaultdict

IMAGE_WORKLOAD = 'bakery-two-trays-v1'
QUESTION = 'What color is the left tray in the picture? Reply only RED or BLUE.'


def _chunk(kind, payload):
    return struct.pack('>I',len(payload)) + kind + payload + struct.pack('>I',zlib.crc32(kind + payload))


def _tray_png(case):
    # Indexed RGB; no fonts, external assets, metadata or version-dependent compression.
    raw = bytearray()
    for y in range(96):
        raw.append(0)  # PNG filter: none.
        for x in range(192):
            left = 8 <= x < 88 and 8 <= y < 88
            right = 104 <= x < 184 and 8 <= y < 88
            raw.append((1+case if left else 2-case) if left or right else 0)
    n = len(raw)
    idat = b'\x78\x01\x01' + struct.pack('<HH',n,n^0xffff) + raw + struct.pack('>I',zlib.adler32(raw))
    return (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR',struct.pack('>IIBBBBB',192,96,8,3,0,0,0)) +
            _chunk(b'PLTE',bytes((248,248,248,220,30,30,20,60,220))) + _chunk(b'IDAT',idat) + _chunk(b'IEND',b''))


@dataclass(frozen=True)
class TrayProbe:
    case: int
    pair_id: str
    png: bytes

    @property
    def text(self):return QUESTION

    @property
    def expected(self):return ('RED','BLUE')[self.case]

    @property
    def image_sha256(self):return sha256(self.png).hexdigest()

    def verify_file(self, path):
        with Path(path).open('rb') as stream:
            if stream.read(len(self.png)+1) != self.png:
                raise ValueError('Paired measurement image does not match the fixed tray.')


def image_probe(case, pair_id):
    if type(case) is not int or case not in (0,1) or not isinstance(pair_id,str) or not re.fullmatch('[a-f0-9]{32}',pair_id):
        raise ValueError('Invalid image case or pair identity.')
    return TrayProbe(case,pair_id,_tray_png(case))


def paired_verdict(sources):
    """None: incomparable/incomplete. False: both images ran but their answers did not pass."""
    pairs = defaultdict(list)
    for s in sources:
        pairs[s['pair_id']].append(s)
    if (not pairs or len({s['instance_id'] for s in sources}) != len(sources) or
            len({s['invocation_id'] for s in sources}) != len(sources) or len({s['deployment_key'] for s in sources}) != 1 or
            len({(s['actual_input'],s['template_input']) for s in sources}) != 1 or
            any(s['reused_input'] != 0 for s in sources) or
            any(sorted(s['image_case'] for s in pair) != [0,1] for pair in pairs.values())):
        return None
    return all(s['correct'] and s['actual_output'] > 0 and s['stop_reason'] in ('stop','eos') for s in sources)


def run_pair(directory, trial):
    """Each callback must acquire and release its own engine. No second launch after a refusal."""
    from .civilian_admission import EARLY_ABORT
    pair_id = uuid.uuid4().hex
    results = []
    for case in range(2):
        tray = image_probe(case,pair_id)
        folder = directory/f'case-{case}'; folder.mkdir()
        path = folder/'trays.png'
        with path.open('xb') as stream:
            stream.write(tray.png)
        source = trial(tray,path)
        if source['min_ram_mib'] < EARLY_ABORT[0] or source['min_vram_mib'] < EARLY_ABORT[1]:
            raise RuntimeError('Image measurement missed the early-abort margin; no further trial.')
        results.append(source)
    return paired_verdict(results)
