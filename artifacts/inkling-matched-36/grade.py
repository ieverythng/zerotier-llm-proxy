"""Offline exact scorer: score answers only. Never evaluate or repair model text."""
import json
from pathlib import Path
ROOT=Path(__file__).parent

def unique(pairs):
    obj={}
    for key,value in pairs:
        if key in obj:raise ValueError('duplicate key')
        obj[key]=value
    return obj

def parse(text):
    def reject(s):raise ValueError('nonfinite number')
    return json.loads(text,object_pairs_hook=unique,parse_constant=reject)

def same(a,b):
    if type(a) is not type(b):return False
    if isinstance(a,list):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
    return a==b

def grade_map(expected,answers):
    if not isinstance(answers,dict) or set(answers)-set(expected):raise ValueError('unexpected question identifiers or non-object')
    return {k:('missing' if k not in answers else 'pass' if same(v,answers[k]) else 'fail') for k,v in expected.items()}

if __name__=='__main__':
    import sys
    key=parse((ROOT/'answer-key.json').read_text(encoding='utf8')); doc=parse(Path(sys.argv[1]).read_text(encoding='utf8')); answers=doc['answers'];print(json.dumps(grade_map(key,answers),indent=2))
