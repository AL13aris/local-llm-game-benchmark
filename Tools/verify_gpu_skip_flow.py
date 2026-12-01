"""Fixture orchestration only: skip two models, preserve blank rows, advance to the next."""
import contextlib
import hashlib
import io
import json
import pathlib
import sys
import uuid
from unittest.mock import patch
import model_server
import export_matrix
import run_matrix as matrix
import run_all_models as base

def main():
    root=pathlib.Path(__file__).resolve().parents[1]
    folder=root/'Saved/Validation'/('GPUSkipFlow_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    registry=base.read_json(root/'Config/BenchmarkModels.json');registry.update(testFixture=True,models=[])
    registry['runtimePlan']['launchPrefixArguments']=[str(root/'Tools/fixture_batch_server.py')]
    for name in ('partial','oom'):
        file=folder/(name+'.gguf');file.write_bytes(b'GGUF'+name.encode())
        registry['models'].append(dict(id='TEST_SKIP_'+name,label='TEST_FIXTURE_'+name,enabled=True,relativePath=file.relative_to(root).as_posix(),sizeBytes=file.stat().st_size,sha256=hashlib.sha256(file.read_bytes()).hexdigest(),benchmarkConfig='Config/Models/E2B.json',quantization='TEST_NOT_A_MODEL'))
    plan=base.read_json(root/'Config/BenchmarkMatrix.json');plan['calibration']['enabled']=False
    base.save_json(folder/'registry.json',registry);base.save_json(folder/'plan.json',plan)
    visited=[]
    class FakeServer:
        def __init__(self,a,r,reg,model,exe,arguments,directory,record,cancel):self.model=model;self.record=record
        def start(self):
            visited.append(self.model['id']);self.record.update(server_start_count=1,server_stopped_after_model=True)
            status='SkippedPartialGPUOffload' if self.model['id'].endswith('partial') else 'SkippedInsufficientVRAM'
            self.record['gpu_offload_verification']=dict(status='Partial' if status=='SkippedPartialGPUOffload' else 'Unverified',full_gpu_layers_verified=False)
            raise base.ModelProblem(status,'TEST_FIXTURE: simulated exclusion, no real memory shortage')
    def prepare(a,r,m,file,version,reg,p,d,cancel):
        export=d/'export';export.mkdir();base.save_json(export/'cases.json',dict(tasks=[]));return export,{},[]
    def export_model(r,report,model,runtime):
        data=export_matrix.build_data(report,model);out=pathlib.Path(model['directory'])/'metadata_only.json';base.save_json(out,data);return out
    def comparison(r,report,d,runtime):
        out=d/'comparison_metadata_only.json';base.save_json(out,dict(test_fixture=True,no_xlsx_generated=True));return out
    stream=io.StringIO()
    with patch.object(model_server,'ModelServer',FakeServer),patch.object(matrix,'prepare_requests',prepare),patch.object(export_matrix,'find_spreadsheet_runtime',lambda r:None),patch.object(export_matrix,'export_model',export_model),patch.object(export_matrix,'export_comparison',comparison),contextlib.redirect_stdout(stream):
        code=matrix.main(['--registry',str(folder/'registry.json'),'--plan',str(folder/'plan.json'),'--server-exe',sys.executable,'--verification-headless','--export'])
    text=stream.getvalue();(folder/'console.log').write_text(text,encoding='utf-8')
    assert code==0 and visited==['TEST_SKIP_partial','TEST_SKIP_oom'],text
    summary=pathlib.Path(next(line.split('=',1)[1] for line in text.splitlines() if line.startswith('MATRIX_SUMMARY=')))
    report=base.read_json(summary)
    assert report['test_fixture'] and report['progress']['actual_main']==0 and report['progress']['percent']==100
    for model,status in zip(report['models'],('SkippedPartialGPUOffload','SkippedInsufficientVRAM')):
        assert model['status']==status and all(c['status']==status and c['sent']==0 and c['not_run']==100 for c in model['conditions'])
        data=base.read_json(pathlib.Path(model['directory'])/'metadata_only.json')
        assert len(data['main'])==1600 and all(row[6]=='NotRun' and row[11] is None for row in data['main'])
    proof=dict(passed=True,test_fixture=True,no_generation_requests=True,no_xlsx_generated=True,next_model_visited=True,unmeasured_rows=3200,summary=str(summary))
    base.save_json(folder/'verification.json',proof);print('GPU_SKIP_FLOW_VERIFIED='+str(folder/'verification.json'),flush=True)

if __name__=='__main__':main()
