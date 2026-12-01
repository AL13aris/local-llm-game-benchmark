"""Render all ten map/option combinations without LLM and verify the actual applied settings."""
import argparse
import pathlib
import uuid
import run_all_models as base
from run_matrix import validate_plan
from load_scene import preflight_landscapes


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine-root',default=r'C:\Program Files\Epic Games\UE_5.7')
    parser.add_argument('--seconds',type=int)
    args=parser.parse_args()
    args.verification_headless=False
    root=pathlib.Path(__file__).resolve().parents[1]
    plan=base.read_json(root/'Config/BenchmarkMatrix.json')
    if args.seconds is not None: plan['landscape']['qualificationSeconds']=args.seconds
    args.seconds=plan['landscape']['qualificationSeconds']
    validate_plan(plan)
    folder=root/'Saved/Validation'/('LandscapeOptions_'+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    def cancel():
        if (folder/'STOP').exists(): raise base.BatchStop('Landscape options check cancelled')
    with base.batch_lock(root/'Saved/BenchmarkBatches'):
        base.check_unreal_closed()
        base.assert_port_free(8080)
        print('OPTIONS_DIRECTORY='+str(folder),flush=True)
        scenes=preflight_landscapes(args,root,plan,folder,cancel)
        assert len(scenes)==10
        for scene in scenes:
            assert scene['graphics_verified'] and scene['qualified'],scene['id']
            assert scene['load_profile']['landscapes']>0 and scene['load_profile']['unique_meshes']>=50
            assert scene['ue_only_baseline']['fps']>0
            baseline=scene['ue_only_baseline']
            assert baseline['sample_interval_seconds']==plan['landscape']['qualificationSampleIntervalSeconds']
            assert baseline['minimum_valid_gpu_samples']==plan['landscape']['minimumValidGpuSamples']
            assert baseline['elapsed_seconds']>=args.seconds
            assert all(baseline['gpu_valid_sample_counts_by_uuid'][uuid]>=baseline['minimum_valid_gpu_samples'] for uuid in baseline['gpu_median_by_uuid'])
        result=dict(passed=True,real_render=True,no_llm_requests=True,condition_count=10,seconds_per_option=args.seconds,scenes=scenes)
        base.save_json(folder/'summary.json',result)
        base.save_json(root/'Saved/Validation/landscape_options_results.json',dict(passed=True,summary=str(folder/'summary.json')))
        base.check_unreal_closed()
        print('OPTIONS_CHECK_PASSED',flush=True)


if __name__=='__main__': main()
