"""Verify Excel input metadata without starting inference or invoking an XLSX library."""
import argparse
import json
import pathlib
import uuid
from export_matrix import build_data

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=pathlib.Path,required=True)
    args=parser.parse_args()
    root=pathlib.Path(__file__).resolve().parents[1]
    plan=json.loads((root/'Config/BenchmarkMatrix.json').read_text(encoding='utf-8'))
    scenes=json.loads(args.source.read_text(encoding='utf-8'))
    assert len(scenes)==10 and all(c['qualified'] for c in scenes)
    folder=root/'Saved/Validation'/('BaselineMetadata_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    model=dict(id='TEST_BASELINE_METADATA',label='Metadata verification',directory=str(folder),
               export_directory=str(folder/'not_exported'),conditions=[dict(c,status='NotRunVerification') for c in plan['conditions']])
    report=dict(plan=plan,batch_id='TEST_BASELINE_METADATA',development_run=True,test_fixture=True,
                null_rhi=True,runtime_version='NO_INFERENCE',request_client_sha256='NOT_USED',calibration=dict(landscapes=scenes))
    data=build_data(report,model)
    assert len(data['main'])==1600 and all(r[6]=='NotRun' for r in data['main'])
    metadata=dict(data['metadata'])
    for scene in scenes:
        baseline=json.loads(metadata[scene['id']+' UE 단독 사전 측정'])
        assert baseline['seconds']==5 and baseline['sample_interval_seconds']==.25 and baseline['minimum_valid_gpu_samples']==10
        assert baseline['resource_sample_count']>=10 and baseline['elapsed_seconds']>=5
    (folder/'excel_data.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8')
    proof=dict(passed=True,metadata_only=True,no_workbook_runtime_invoked=True,no_llm_requests=True,
               test_fixture_main_rows=1600,real_baseline_conditions_checked=len(scenes),source=str(args.source))
    (folder/'verification.json').write_text(json.dumps(proof,indent=2)+'\n',encoding='utf-8')
    print('BASELINE_METADATA_VERIFIED='+str(folder/'verification.json'),flush=True)

if __name__=='__main__':main()
