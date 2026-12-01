"""Short real-model setup verification, NOT the 1600-request measured experiment."""
import argparse
import copy
import json
import pathlib
import re
import socket
import subprocess
import uuid
from types import SimpleNamespace
import run_all_models as base
import run_matrix as matrix
from ue_runtime import module_path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',action='append',dest='models')
    parser.add_argument('--with-ue',action='store_true')
    parsed=parser.parse_args()
    root=pathlib.Path(__file__).resolve().parents[1]
    registry=base.read_json(root/'Config/BenchmarkModels.json')
    # Startup placement diagnostics only; these setup timings are not paper results.
    registry['runtimePlan']['commonArguments'] += ['-lv','4']
    models=base.validate_registry(root,registry,parsed.models)
    plan=base.read_json(root/'Config/BenchmarkMatrix.json')
    plan['mainRequestsPerCondition']=1
    plan['baselineSeconds']=.5
    plan['conditions'][1]['boxes']=20
    plan['calibration']['enabled']=False
    directory=root/'Saved/Validation'/('RealModels_'+uuid.uuid4().hex[:8]); directory.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    args=SimpleNamespace(port=port,engine_root=r'C:\Program Files\Epic Games\UE_5.7',measured=False,
        verification_headless=False,load_timeout=300,condition_timeout=300)
    def cancel():
        if (directory/'STOP').exists(): raise base.BatchStop('Setup verification stopped')
    report=dict(status='Running',development_run=True,main_experiment=False,started_utc=base.utc(),
        scope='3 warmups + 3 speed probes + at most 1 main confirmation per selected condition/model; no paper performance',
        ue_module_sha256=base.sha256(module_path(root)),models=[])
    base.save_json(directory/'summary.json',report)
    print('SETUP_DIRECTORY='+str(directory),flush=True)
    with base.batch_lock(root/'Saved/BenchmarkBatches'):
        base.check_unreal_closed()
        executable=base.prepare_runtime(root,registry,None)
        version=subprocess.run([str(executable),'--version'],capture_output=True,text=True,errors='replace',check=True,creationflags=base.HIDDEN)
        report['runtime_version']=version.stdout+version.stderr
        for model in models:
            cancel()
            row=dict(id=model['id'],status='Preparing',conditions=[]); report['models'].append(row)
            folder=directory/model['id'];folder.mkdir()
            try:
                file,digest=base.ensure_model(root,model,False,cancel)
                row['sha256']=digest
                export,config,server_args=matrix.prepare_requests(args,root,model,file,report['runtime_version'],registry,plan,folder,cancel)
                row['export_directory']=str(export)
                for condition in plan['conditions'][:2 if parsed.with_ue else 1]:
                    c=dict(condition,condition_id=directory.name+'_'+model['id']+'_'+condition['id'])
                    row['conditions'].append(c)
                    out=folder/c['id'];out.mkdir()
                    print(model['id']+' / '+c['id'],flush=True)
                    matrix.run_condition(args,root,registry,plan,model,executable,server_args,export,config,out,c,cancel)
                    records=base.rows(out/'requests/requests.jsonl')
                    attempts=base.rows(out/'requests/attempts.jsonl')
                    c['all_responses_valid']=bool(records) and all(r['llm_generation_succeeded'] for r in records)
                    c['timings_present']=bool(attempts) and all(a.get('tps_server') is not None and a.get('ttft_client_s') is not None for a in attempts if a.get('protocol_valid'))
                    server_log=(out/'server.log').read_text(encoding='utf-8',errors='replace')
                    offload=re.findall(r'offloaded\s+(\d+)/(\d+)\s+layers to GPU',server_log)
                    c['gpu_offload_layers']=list(map(int,offload[-1])) if offload else None
                    c['full_gpu_offload_verified']=bool(offload) and offload[-1][0]==offload[-1][1]
                    print('  -> '+c['status'],flush=True)
                row['status']='Verified' if all(c['all_responses_valid'] and c['timings_present'] and c['full_gpu_offload_verified'] and c['status'] in ('Completed','SkippedLowTPS') for c in row['conditions']) else 'Failed'
            except (base.ModelProblem,RuntimeError,OSError,ValueError,subprocess.SubprocessError) as error:
                row.update(status='Failed',detail=str(error))
                print(str(error),flush=True)
            base.save_json(directory/'summary.json',report)
        report.update(status='Verified' if all(m['status']=='Verified' for m in report['models']) else 'Failed',ended_utc=base.utc())
        base.save_json(directory/'summary.json',report)
    print('SETUP_SUMMARY='+str(directory/'summary.json'),flush=True)
    return 0 if report['status']=='Verified' else 2


if __name__=='__main__': raise SystemExit(main())
