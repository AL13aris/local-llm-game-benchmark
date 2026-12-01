"""Verify counts, cancellation, skipped rows and ETA without running an experiment."""
import copy
import json
import pathlib
import uuid
from datetime import datetime,timedelta,timezone
from benchmark_progress import snapshot,save

def main():
    root=pathlib.Path(__file__).resolve().parents[1]
    folder=root/'Saved/Validation'/('Progress_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    now=datetime.now(timezone.utc)
    plan=dict(mainRequestsPerCondition=100,warmupRequestsPerCondition=3,speedProbeRequestsPerCondition=3,conditions=[{}]*16)
    conditions=[dict(label='UE 미실행',status='Pending') for _ in range(16)]
    models=[dict(label='검증 모델',conditions=copy.deepcopy(conditions),status='Preparing') for _ in range(2)]
    report=dict(plan=plan,models=models,status='Running',started_utc=(now-timedelta(minutes=10)).isoformat())
    models[0]['conditions'][0].update(status='Completed',sent=100,ended_utc=now.isoformat())
    result=folder/'requests';result.mkdir()
    records=[]
    for i in range(10):
        records.append(dict(is_warmup=i<3,is_speed_probe=3<=i<6,utc_started=(now-timedelta(seconds=20-2*i)).isoformat(),utc_ended=(now-timedelta(seconds=18-2*i)).isoformat()))
    (result/'requests.jsonl').write_text('\n'.join(json.dumps(r) for r in records)+'\n{"unfinished":',encoding='utf-8')
    models[0]['conditions'][1].update(label='UE 부하 1단계',status='Benchmarking',started_utc=now.isoformat(),result_directory=str(result),directory=str(folder),scene='physics_boxes',boxes=340)
    data=snapshot(folder,report)
    assert data['actual_main']==104 and data['planned_main']==3200 and data['completed_conditions']==1
    assert data['estimated_remaining_seconds']>0 and '본 요청 4/100' in data['display_text'] and '실제 상자 340개' in data['display_text']
    models[0]['conditions'][2].update(status='SkippedLowTPS',ended_utc=now.isoformat(),sent=0)
    skipped=snapshot(folder,report)
    assert skipped['actual_main']==104 and skipped['completed_conditions']==2 and skipped['percent']>data['percent']
    report['status']='Cancelled'
    cancelled=snapshot(folder,report)
    assert cancelled['estimated_remaining_seconds'] is None and cancelled['percent']<100
    report['status']='CalibratingWithoutLLM'
    load=folder/'calibration_physics/load';load.mkdir(parents=True)
    (load/'heartbeat.json').write_text('{"boxes":1200}',encoding='utf-8')
    assert '실제 상자 1,200개' in snapshot(folder,report)['display_text']
    report['status']='Running';save(folder,report)
    print(json.dumps(dict(passed=True,progress=str(folder/'progress.json')),ensure_ascii=False))

if __name__=='__main__':main()
