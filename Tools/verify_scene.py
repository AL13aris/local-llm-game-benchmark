"""Short real-render scene check, no LLM and no paper measurements."""
import argparse, pathlib, json, subprocess, sys, time, uuid
import run_all_models as base
import load_scene

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--scene', choices=['landscape','physics','calibration'], default='landscape')
    p.add_argument('--map')
    p.add_argument('--preset',choices=['tower','castle'],default='tower')
    p.add_argument('--quality',choices=['low','medium','high','epic','stress'],default='epic')
    p.add_argument('--overview-scale',type=float)
    p.add_argument('--seconds', type=float, default=20)
    p.add_argument('--engine-root', default=r'C:\Program Files\Epic Games\UE_5.7')
    args=p.parse_args()
    args.verification_headless=False
    root=pathlib.Path(__file__).resolve().parents[1]
    plan=base.read_json(root/'Config/BenchmarkMatrix.json')
    folder=root/'Saved/Validation'/('Scene_'+args.scene+'_'+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    def cancel():
        if (folder/'STOP').exists(): raise base.BatchStop('Scene check cancelled')
    with base.batch_lock(root/'Saved/BenchmarkBatches'):
        base.check_unreal_closed()
        base.assert_port_free(8080)
        print('SCENE_DIRECTORY='+str(folder),flush=True)
        condition_id=f'L_{args.preset.upper()}_{args.quality.upper()}'
        entry=dict(next(c for c in plan['conditions'] if c['id']==condition_id) if args.scene=='landscape' else plan['conditions'][1])
        if args.scene=='calibration': entry['boxes']=plan['calibration']['initialBoxes']
        if args.map: entry.setdefault('landscape',{})['map']=args.map
        if args.overview_scale is not None: entry.setdefault('landscape',{})['overviewScale']=args.overview_scale
        sampler=None
        with (folder/'console.log').open('wb') as log:
            engine=load_scene.start(args,root,plan,entry,folder,cancel,log,calibrate=args.scene=='calibration')
            try:
                sampler=subprocess.Popen([sys.executable,str(root/'Tools/collect_resources.py'),'--pid',str(engine.pid),
                    '--seconds',str(args.seconds),'--output',str(folder/'resources.jsonl')],stdout=log,stderr=subprocess.STDOUT,creationflags=base.HIDDEN)
                while sampler.poll() is None:
                    cancel()
                    if engine.poll() is not None: raise RuntimeError('UE stopped early')
                    time.sleep(.25)
                entry['sampler_exit']=sampler.returncode
                base.save_json(folder/'summary.json',entry)
            finally:
                base.terminate_owned(sampler)
                load_scene.stop(engine,folder)
        print('SCENE_CHECK_COMPLETE',flush=True)

if __name__=='__main__': main()
