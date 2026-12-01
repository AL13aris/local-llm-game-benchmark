"""Regression: a Windows heartbeat replacement gap must not abort a live run."""
import json
import pathlib
import uuid
import time
from run_condition import read_load_heartbeat

def main():
    path=pathlib.Path(__file__).resolve().parent/('.heartbeat-test-'+uuid.uuid4().hex+'.json')
    try:
        path.write_text(json.dumps(dict(stage=7,ready=True)),encoding='utf-8')
        class ReplacingPath:
            def __init__(self): self.calls=0
            def open(self,*args,**kwargs):
                self.calls+=1
                if self.calls==1: raise FileNotFoundError('replacement gap')
                if self.calls==2: raise PermissionError('replacement handle')
                return path.open(*args,**kwargs)
        replacing=ReplacingPath()
        state,age=read_load_heartbeat(replacing)
        assert replacing.calls==3 and state==dict(stage=7,ready=True) and 0<=age<2
        started=time.monotonic()
        try: read_load_heartbeat(path.with_suffix('.absent'))
        except FileNotFoundError: pass
        else: raise AssertionError('Permanent absence was ignored')
        assert .24<=time.monotonic()-started<2
        path.write_text('{',encoding='utf-8')
        try: read_load_heartbeat(path)
        except json.JSONDecodeError: pass
        else: raise AssertionError('Malformed heartbeat was accepted')
    finally:
        path.unlink(missing_ok=True)
    print('PASS: transient replacement retries; permanent missing/corrupt heartbeat fails')

if __name__=='__main__': main()
