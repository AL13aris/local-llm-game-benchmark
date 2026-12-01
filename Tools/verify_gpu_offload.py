"""GPU placement guard tests. Optional real model load only; no generation requests."""
import argparse
import json
import pathlib
import socket
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import patch
import run_all_models as base
from model_server import ModelServer,gpu_offload_observation,cuda_memory_failure

def unit_checks():
    assert gpu_offload_observation('offloaded 25/25 layers to GPU')['full_gpu_layers_verified']
    assert gpu_offload_observation('offloaded 1/25 layers to GPU')['status']=='Partial'
    assert gpu_offload_observation('offloaded 0/25 layers to GPU')['status']=='Partial'
    assert gpu_offload_observation('offloaded 26/25 layers to GPU') is None
    assert gpu_offload_observation('CPU_Mapped model buffer size = 100 MiB') is None
    assert gpu_offload_observation('offloaded 25/25 layers to GPU\nCPU_Mapped model buffer size = 100 MiB')['status']=='Verified'
    assert cuda_memory_failure('CUDA error: out of memory')
    assert cuda_memory_failure('cudaMalloc failed: out of memory')
    assert not cuda_memory_failure('cudaMallocHost failed: out of memory')
    assert not cuda_memory_failure('CPU allocation failed: out of memory')
    assert not cuda_memory_failure('CUDA error: an illegal memory access was encountered')
    root=pathlib.Path(__file__).resolve().parents[1]
    folder=root/'Saved/Validation'/('GPUAllocationFixture_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    for index,(message,expected) in enumerate([('CUDA error: out of memory','SkippedInsufficientVRAM'),('CPU allocation failed: out of memory','ModelLoadFailed'),('CUDA error: an illegal memory access was encountered','ModelLoadFailed')]):
        directory=folder/str(index);directory.mkdir();record={}
        class DeadProcess:
            pid=424242;returncode=1
            def poll(self):return self.returncode
        def failed_start(*args,**kwargs):
            kwargs['stdout'].write(message.encode());kwargs['stdout'].flush();return DeadProcess()
        owner=ModelServer(SimpleNamespace(port=port,load_timeout=1),root,dict(runtimePlan={}),dict(id='TEST_ALLOCATION'),pathlib.Path('NOT_EXECUTED'),[],directory,record,lambda:None)
        with patch('model_server.subprocess.Popen',failed_start):
            try:owner.start()
            except base.ModelProblem as error:assert error.status==expected,(message,error.status)
            else:raise AssertionError('Failed allocation accepted')
        assert record['server_stopped_after_model']
        if expected=='SkippedInsufficientVRAM':assert record['gpu_offload_verification']['status']=='AllocationFailed'

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--real',action='store_true')
    parser.add_argument('--model',default='gemma4-e2b-ud-q4-k-xl')
    parser.add_argument('--full-only',action='store_true')
    args=parser.parse_args();unit_checks()
    if not args.real:
        print('GPU_OFFLOAD_GUARDS_PASSED');return
    root=pathlib.Path(__file__).resolve().parents[1]
    base.check_unreal_closed()
    folder=root/'Saved/Validation'/('GPUOffload_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    registry=base.read_json(root/'Config/BenchmarkModels.json')
    model=next(m for m in registry['models'] if m['id']==args.model)
    path,digest=base.ensure_model(root,model,False,lambda:None)
    report=dict(passed=False,no_generation_requests=True,main_experiment=False,partial_test_forced=not args.full_only,model_id=model['id'],models=[])
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    load_args=argparse.Namespace(port=port,load_timeout=120)
    for name,partial in ([('full',False)] if args.full_only else [('full',False),('forced_partial',True)]):
        directory=folder/name;directory.mkdir()
        arguments=base.runtime_arguments(registry,model,path,port,root)
        if partial:arguments[arguments.index('--n-gpu-layers')+1]='1'
        record=dict(mode=name,model_sha256=digest)
        owner=ModelServer(load_args,root,registry,model,base.inside(root,registry['runtimePlan']['targetExecutable']),arguments,directory,record,lambda:None)
        try:
            try:owner.start();record['result']='Accepted'
            except base.ModelProblem as error:record.update(result=error.status,detail=str(error))
            assert record['result']==('SkippedPartialGPUOffload' if partial else 'Accepted'),record
            assert record['gpu_offload_verification']['status']==('Partial' if partial else 'Verified')
        finally:owner.close()
        assert record['server_stopped_after_model']
        base.assert_port_free(port)
        report['models'].append(record)
        print(name+': '+record['result'],flush=True)
    report['passed']=True;base.save_json(folder/'summary.json',report)
    print('GPU_OFFLOAD_SUMMARY='+str(folder/'summary.json'),flush=True)

if __name__=='__main__':main()
