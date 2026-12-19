"""Load only the offline, pinned Qwen reference tokenizer. No model or Hub fallback."""
import hashlib
import importlib
from functools import lru_cache
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]/'.runtime/qwen4-reference-849378c8'
PINS={'encoding_qwen4.py':'ab094b2bfaa3c499007664ae8722eeaac3740ed6',
      'tokenization_qwen4.py':'b2dbd06411f0e0de33f78b4f2e3bd649dc60f638',
      'tokenizer_config.json':'2b41c8b4e2d42db09607c728785cb5e2bb47b60a',
      'tiktoken.model':'0962a705e31bbe4a227efd28017240ad97378a5aeb16ea0fa0b818048dda7315'}

@lru_cache(maxsize=1)
def publisher():
    # Control exactly which optional configuration and Python files are visible to the loader.
    if {p.name for p in ROOT.iterdir()}!=set(PINS): raise RuntimeError('Expected the four pinned publisher tokenizer files.')
    for name,pin in PINS.items():
        data=(ROOT/name).read_bytes()
        digest=hashlib.sha256(data) if len(pin)==64 else hashlib.sha1(f'blob {len(data)}\0'.encode()+data)
        if digest.hexdigest()!=pin: raise RuntimeError('Unexpected publisher tokenizer revision.')
    sys.path.insert(0,str(ROOT.parent))
    try: cls=importlib.import_module(ROOT.name+'.tokenization_qwen4').Qwen4Tokenizer
    finally: sys.path.remove(str(ROOT.parent))
    return cls.from_pretrained(str(ROOT),local_files_only=True)
