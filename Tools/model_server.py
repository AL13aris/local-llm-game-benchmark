"""Own exactly one inference process per model and verify prompt-slot reset."""
import json
import re
import subprocess
import urllib.request
import run_all_models as base

MODEL_SKIP_STATUSES = {'SkippedPartialGPUOffload','SkippedInsufficientVRAM'}


def gpu_offload_observation(log):
    log=re.sub(r'\x1b\[[0-9;]*m','',log)
    matches=re.findall(r'offloaded\s+(\d+)/(\d+)\s+layers to GPU',log,re.IGNORECASE)
    if not matches:return None
    loaded,total=map(int,matches[-1])
    if total<=0 or not 0<=loaded<=total:return None
    return dict(status='Verified' if loaded==total else 'Partial',loaded_layers=loaded,total_layers=total,
                full_gpu_layers_verified=loaded==total,evidence=f'offloaded {loaded}/{total} layers to GPU',
                scope='Runtime-reported layer placement; not proof of Windows dedicated VRAM residency')


def cuda_memory_failure(log):
    return next((line for line in log.splitlines() if re.search(r'(CUDA error[^\n]*out of memory|\bcudaMalloc(?:Async)?\b[^\n]*(failed|out of memory))',line,re.IGNORECASE)),None)


class ModelServer:
    def __init__(self,args,root,registry,model,executable,arguments,directory,record,cancel):
        self.args,self.root,self.model,self.record,self.cancel=args,root,model,record,cancel
        self.process=None;self.log=None
        self.command=[str(executable),*registry['runtimePlan'].get('launchPrefixArguments',[]),*arguments]
        self.directory=directory
        self.fixture=registry.get('testFixture',False)
    def read_log(self):
        return (self.directory/'server.log').read_text(encoding='utf-8',errors='replace')
    def check_offload(self,required=False):
        if self.fixture:
            self.record['gpu_offload_verification']=dict(status='FixtureNotChecked',full_gpu_layers_verified=False)
            return
        observation=self.record.get('gpu_offload_verification') or gpu_offload_observation(self.read_log())
        if observation:
            self.record['gpu_offload_verification']=observation
            if observation['status']=='Partial':
                raise base.ModelProblem('SkippedPartialGPUOffload',f"GPU layers {observation['loaded_layers']}/{observation['total_layers']}; full GPU layer placement is required")
        elif required:
            self.record['gpu_offload_verification']=dict(status='Unverified',full_gpu_layers_verified=False)
            raise base.ModelProblem('GPUOffloadVerificationFailed','Runtime log did not confirm all layers on GPU')
    def start(self):
        base.assert_port_free(self.args.port)
        self.log=(self.directory/'server.log').open('wb')
        self.record.update(server_command=self.command,server_working_directory=str(self.root),server_started_utc=base.utc())
        try:
            self.process=subprocess.Popen(self.command,cwd=str(self.root),stdout=self.log,stderr=subprocess.STDOUT,creationflags=base.HIDDEN)
            self.record.update(server_pid=self.process.pid,server_start_count=1)
            self.ready()
        except BaseException as error:
            memory_error=cuda_memory_failure(self.read_log())
            self.close()
            if isinstance(error,base.ModelProblem) and error.status in ('ModelLoadFailed','ModelLoadTimeout') and memory_error:
                self.record['cuda_memory_failure']=memory_error
                self.record['gpu_offload_verification']=dict(status='AllocationFailed',full_gpu_layers_verified=False,
                    reported_placement=self.record.get('gpu_offload_verification'))
                raise base.ModelProblem('SkippedInsufficientVRAM',memory_error) from error
            raise
        return self
    def ready(self):
        def guarded_cancel():
            self.cancel()
            self.check_offload()
        base.load_ready(self.process,f'http://127.0.0.1:{self.args.port}',self.model['id'],self.args.load_timeout,guarded_cancel)
        self.check_offload(required=True)
    def request(self,path,post=False):
        self.cancel()
        request=urllib.request.Request(f'http://127.0.0.1:{self.args.port}'+path,
            data=b'{}' if post else None,headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(request,timeout=10) as response:return json.load(response)
    def reset(self):
        self.ready()
        result=dict(started_utc=base.utc(),status='Resetting',slots=[])
        try:
            slots=self.request('/slots')
            if not isinstance(slots,list) or not slots:raise ValueError('No prompt slots')
            for slot in slots:
                id=slot.get('id')
                if type(id) is not int or slot.get('is_processing') is not False:raise ValueError('Slot is not idle')
                first=self.request(f'/slots/{id}?action=erase',True)
                second=self.request(f'/slots/{id}?action=erase',True)
                for response in [first,second]:
                    if response.get('id_slot')!=id or type(response.get('n_erased')) is not int or response['n_erased']<0:
                        raise ValueError('Invalid slot erase response')
                if second['n_erased']!=0:raise ValueError('Prompt slot still contains tokens')
                result['slots'].append(dict(id=id,erase=first,empty_confirmation=second))
            self.ready()
            result.update(status='Verified',ended_utc=base.utc())
            return result
        except (OSError,ValueError,TypeError,KeyError) as error:
            raise base.ModelProblem('CacheResetFailed',str(error)) from error
    def close(self):
        base.terminate_owned(self.process)
        if self.log:self.log.close();self.log=None
        self.record.update(server_stopped_after_model=self.process is None or self.process.poll() is not None,server_ended_utc=base.utc())
