"""Reject mislabeled quality/camera/gate plans before a long benchmark can start."""
import copy
import json
import pathlib
from run_matrix import validate_plan
from matrix_plan import render_settings, validate_graphics, QUALITY_GROUPS

plan=json.loads((pathlib.Path(__file__).resolve().parents[1]/'Config/BenchmarkMatrix.json').read_text(encoding='utf-8'))
validate_plan(plan)
assert len(plan['conditions'])*plan['mainRequestsPerCondition']==1600
assert len(plan['conditions'])*(plan['warmupRequestsPerCondition']+plan['speedProbeRequestsPerCondition'])==96
for mutate in (
    lambda p:p['conditions'][6]['graphics'].update(maxFPS=0),
    lambda p:p['conditions'][6].update(requireGpuQualification=True),
    lambda p:p['conditions'][10].update(requireGpuQualification=False),
    lambda p:p['conditions'][7]['landscape']['camera'].__setitem__(0,0),
    lambda p:p['conditions'].__delitem__(-1),
    lambda p:p['calibration'].update(windowSeconds=0),
    lambda p:p['calibration'].update(stepSettleSeconds=-1),
    lambda p:p['landscape'].update(qualificationSeconds=4),
    lambda p:p['landscape'].update(qualificationSampleIntervalSeconds=0),
    lambda p:p['landscape'].update(minimumValidGpuSamples=21),
    lambda p:p.update(fullGPUOffloadRequired=False),
):
    bad=copy.deepcopy(plan); mutate(bad)
    try: validate_plan(bad)
    except ValueError: pass
    else: raise AssertionError('Invalid plan accepted')
for c in plan['conditions'][6:]:
    settings=render_settings(plan,c)
    graphics={f'sg.{g}Quality':str(settings['qualityLevel']) for g in QUALITY_GROUPS}
    graphics.update({'r.VSync':'0','r.DynamicRes.OperationMode':'0','r.ScreenPercentage':str(settings['screenPercentage']),'t.MaxFPS':str(settings['maxFPS'])})
    profile=dict(graphics=graphics,viewport_width=1920,viewport_height=1080,smooth_frame_rate=False,fixed_frame_rate=False)
    assert validate_graphics(profile,settings,1920,1080)
    graphics['sg.TextureQuality']='99'
    try: validate_graphics(profile,settings,1920,1080)
    except ValueError: pass
    else: raise AssertionError('Wrong effective preset accepted')
print('PLAN_CHECK_PASSED: 16 conditions,1600 main,96 preparation; mismatched FPS/gate/camera/preset rejected')
