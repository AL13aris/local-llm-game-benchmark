"""Real rendered physics calibration only. No LLM, no paper measurements."""
import argparse
import json
import pathlib
import time
import uuid
import load_scene
import run_all_models as base

def main():
    root=pathlib.Path(__file__).resolve().parents[1]
    base.check_unreal_closed()
    folder=root/'Saved/Validation'/('PhysicsRefresh_'+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
    plan=base.read_json(root/'Config/BenchmarkMatrix.json')
    entry=dict(stage=5,boxes=plan['calibration']['initialBoxes'],scene='physics_boxes')
    args=argparse.Namespace(verification_headless=False,engine_root=r'C:\Program Files\Epic Games\UE_5.7')
    def cancel():
        if (folder/'STOP').exists():raise base.BatchStop('Verification stopped')
    with (folder/'console.log').open('wb') as log:
        engine=load_scene.start(args,root,plan,entry,folder,cancel,log,calibrate=True)
        try:time.sleep(3)
        finally:load_scene.stop(engine,folder)
    profile=entry['load_profile']
    assert profile['container_rendering']=='invisible_collision_only'
    assert profile['calibration_step_settle_seconds']==plan['calibration']['stepSettleSeconds'] and profile['calibration_stable_windows']>=3
    assert profile['calibration_window_seconds']==plan['calibration']['windowSeconds']==1
    windows=base.rows(folder/'load/calibration_windows.jsonl')
    assert all(1<=w['duration_s']<1.5 for w in windows)
    assert len(windows)>=3 and all(w['fps']<=60 and w['boxes']==profile['target_boxes'] for w in windows[-3:])
    assert profile['graphics']['t.MaxFPS']=='0' and profile['target_boxes']>=1000
    frames=base.rows(folder/'load/frames.jsonl')
    assert any(f['ready'] and f['moving_bodies']>0 and f['boxes']==profile['target_boxes'] for f in frames)
    base.check_unreal_closed()
    result=dict(passed=True,no_llm_requests=True,main_experiment=False,profile=profile,folder=str(folder))
    base.save_json(folder/'verification.json',result)
    print(json.dumps(result,ensure_ascii=False),flush=True)

if __name__=='__main__':main()
