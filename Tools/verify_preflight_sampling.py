"""Short-baseline telemetry guards: real zero, missing data and per-device thresholds."""
from load_scene import summarize_baseline_gpu

def sample(uuid='gpu0',utilization=98,memory=4000):
    return dict(gpu_devices=[dict(uuid=uuid,utilization_pct=utilization,used_mib=memory)])

def main():
    assert not summarize_baseline_gpu([sample()]*9,10)['medians']
    result=summarize_baseline_gpu([sample()]*10,10)
    assert result['medians']=={'gpu0':98} and result['counts']=={'gpu0':10}
    assert not summarize_baseline_gpu([sample()]*5+[sample('gpu1')]*5,10)['medians']
    invalid=[sample(utilization=None),sample(utilization=float('nan')),sample(utilization=float('inf')),
             sample(utilization=-1),sample(utilization=101),sample(memory=None),sample(memory=-1),
             sample(memory=float('nan')),sample(utilization=False),dict(gpu_devices=None)]
    assert not summarize_baseline_gpu([sample()]*9+invalid,10)['medians']
    result=summarize_baseline_gpu([sample(utilization=0,memory=0)]*10,10)
    assert result['medians']=={'gpu0':0} and result['memory_peak']==0
    result=summarize_baseline_gpu([sample()]*20,10)
    assert result['counts']['gpu0']==20
    print('PREFLIGHT_SAMPLING_PASSED: 9 rejected,10 accepted,per-device counts,invalid readings excluded,true zero preserved')

if __name__=='__main__':main()
