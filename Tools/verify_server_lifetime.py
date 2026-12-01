"""Short real A/B setup audit, not the 1600-request experiment or an equivalence test."""
import argparse
import copy
import pathlib
import socket
import statistics
import uuid
from types import SimpleNamespace
import run_all_models as base
import run_matrix as matrix
from model_server import ModelServer


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',action='append',dest='models')
    args=parser.parse_args()
    root=pathlib.Path(__file__).resolve().parents[1]
    registry=base.read_json(root/'Config/BenchmarkModels.json')
    models=base.validate_registry(root,registry,args.models or ['gemma4-e2b-ud-q4-k-xl'])
    folder=root/'Saved/Validation'/('ServerLifetime_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    report=dict(status='Running',main_experiment=False,equivalence_established=False,
        scope='3 warmups + 3 probes + 3 main confirmations per condition; E0 / real U1 with 20 boxes / E0',models=[])
    def cancel():
        if (folder/'STOP').exists():raise base.BatchStop('Audit stopped')
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    a=SimpleNamespace(port=port,engine_root='NOT_INSTALLED',measured=False,verification_headless=False,load_timeout=300,condition_timeout=300)
    with base.batch_lock(root/'Saved/BenchmarkBatches'):
        base.check_unreal_closed()
        executable=base.prepare_runtime(root,registry,None)
        for index,model in enumerate(models):
            file,digest=base.ensure_model(root,model,False,cancel)
            for restart in ([True,False] if index%2==0 else [False,True]):
                mode='fresh' if restart else 'persistent'
                directory=folder/model['id']/mode;directory.mkdir(parents=True)
                plan=copy.deepcopy(base.read_json(root/'Config/BenchmarkMatrix.json'))
                plan.update(mainRequestsPerCondition=3,baselineSeconds=.5,serverRestartPerCondition=restart)
                plan['conditions'][1]['boxes']=20
                row=dict(id=model['id'],mode=mode,status='Running',conditions=[]);report['models'].append(row)
                owner=None
                try:
                    export,config,server_args=matrix.prepare_requests(a,root,model,file,registry['runtimePlan']['installedVersion'],registry,plan,directory,cancel)
                    if not restart:owner=ModelServer(a,root,registry,model,executable,server_args,directory,row,cancel).start()
                    for step,original in enumerate([plan['conditions'][0],plan['conditions'][1],plan['conditions'][0]]):
                        entry=dict(original,condition_id=f'{folder.name}_{mode}_{step}')
                        row['conditions'].append(entry)
                        out=directory/(str(step)+'_'+entry['id']);out.mkdir()
                        print(model['id']+' '+mode+' '+entry['id'],flush=True)
                        matrix.run_condition(a,root,registry,plan,model,executable,server_args,export,config,out,entry,cancel,server_owner=owner)
                        assert entry['status']=='Completed' and entry['succeeded']==entry['sent']==3
                        assert entry['cache_reset']['status']=='Verified' and entry['request_cache_verified']
                        assert entry['warmups']==entry['probes']==3 and entry['owned_processes_stopped']
                        requests=base.rows(out/'requests/requests.jsonl')
                        ids={r['request_id'] for r in requests if not r['is_warmup'] and not r['is_speed_probe']}
                        attempts=[r for r in base.rows(out/'requests/attempts.jsonl') if r['request_id'] in ids and r['attempt_index']==0]
                        entry['main_tps_median']=statistics.median(r['tps_server'] for r in attempts)
                        entry['main_ttft_median_s']=statistics.median(r['ttft_client_s'] for r in attempts)
                        print('  Verified PID='+str(entry['server_pid']),flush=True)
                    pids={e['server_pid'] for e in row['conditions']}
                    assert len(pids)==(3 if restart else 1)
                    if not restart:
                        assert row['conditions'][1]['cache_reset']['slots'][0]['erase']['n_erased']>0
                    row['status']='Verified'
                except Exception as error:
                    row.update(status='Failed',detail=str(error));raise
                finally:
                    if owner:owner.close()
                    base.save_json(folder/'summary.json',report)
        base.check_unreal_closed();base.assert_port_free(port)
    report['status']='Verified';base.save_json(folder/'summary.json',report)
    print('AUDIT_SUMMARY='+str(folder/'summary.json'),flush=True)


if __name__=='__main__':main()
