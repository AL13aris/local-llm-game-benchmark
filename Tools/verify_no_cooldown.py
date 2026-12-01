"""Verify immediate sequential requests with a server that remains busy after output. No LLM/UE."""
import argparse
import copy
import json
import pathlib
import statistics
import subprocess
import sys
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from fixture_server import Handler


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=pathlib.Path,required=True)
    args=parser.parse_args()
    root=pathlib.Path(__file__).resolve().parents[1]
    folder=root/'Saved/Validation'/('NoCooldown_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    state=dict(release=0,overlaps=0,busy_polls=0,starts=[])
    lock=threading.Lock()
    class BusyHandler(Handler):
        def do_GET(self):
            if self.path=='/slots':
                with lock:
                    busy=time.perf_counter()<state['release']
                    state['busy_polls']+=int(busy)
                return self.json_reply([dict(id=0,is_processing=busy)])
            return super().do_GET()
        def do_POST(self):
            with lock:
                now=time.perf_counter()
                state['overlaps']+=int(now<state['release'])
                state['starts'].append(now)
                state['release']=now+.15
            return super().do_POST()
    server=ThreadingHTTPServer(('127.0.0.1',0),BusyHandler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    source=folder/'source';source.mkdir()
    manifest=json.loads((args.source/'manifest.json').read_text(encoding='utf-8'))
    settings=manifest['settings']
    # Replace existing case-insensitive settings rather than introducing aliases.
    overrides=dict(endpoint=f'http://127.0.0.1:{server.server_port}/normal',
                   healthURL=f'http://127.0.0.1:{server.server_port}/health',
                   slotsURL=f'http://127.0.0.1:{server.server_port}/slots',cooldownSeconds=0,
                   bDevelopmentRun=True,attemptTimeoutSeconds=3,requestTimeoutSeconds=10,idleTimeoutSeconds=5)
    manifest['settings']={k:v for k,v in settings.items() if k.lower() not in {n.lower() for n in overrides}}
    manifest['settings'].update(overrides)
    manifest.update(test_fixture=True,main_experiment=False)
    (source/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False),encoding='utf-8')
    (source/'cases.json').write_bytes((args.source/'cases.json').read_bytes())
    started=time.perf_counter()
    try:
        result=subprocess.run([sys.executable,str(root/'Tools/run_condition.py'),'--source',str(source),
            '--model-id','TEST_NO_COOLDOWN','--environment','E0','--output-directory',str(folder/'requests')],
            capture_output=True,text=True,errors='replace',timeout=80,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        (folder/'console.log').write_text(result.stdout+result.stderr,encoding='utf-8')
        assert result.returncode==0,result.stderr
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)
    records=[json.loads(x) for x in (folder/'requests/requests.jsonl').read_text(encoding='utf-8').splitlines()]
    main=[r for r in records if not r['is_warmup'] and not r['is_speed_probe']]
    assert len(main)==100 and all(r['llm_generation_succeeded'] for r in main)
    assert sum(r['is_warmup'] for r in records)==sum(r['is_speed_probe'] for r in records)==3
    gaps=[b-a for a,b in zip(state['starts'],state['starts'][1:])]
    assert state['overlaps']==0 and state['busy_polls']>0
    assert statistics.median(gaps)<.8,statistics.median(gaps)
    report=dict(passed=True,fixture_only=True,actual_llm_requests=0,main_experiment=False,
        main_requests=100,warmups=3,probes=3,fixed_cooldown_seconds=0,
        busy_polls=state['busy_polls'],overlapping_requests=0,median_request_start_gap_s=statistics.median(gaps),
        elapsed_s=time.perf_counter()-started)
    (folder/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report),flush=True)
    print('VERIFICATION='+str(folder/'verification.json'),flush=True)


if __name__=='__main__':main()
