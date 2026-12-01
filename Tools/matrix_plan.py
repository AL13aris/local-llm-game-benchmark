"""Shared condition identifiers and explicit render settings for the 1,600-request plan."""
import math
MAPS = ('TOWER', 'CASTLE')
OPTIONS = ('LOW', 'MEDIUM', 'HIGH', 'EPIC', 'STRESS')
OPTION_LABELS = dict(zip(OPTIONS, ('낮음 (Low)', '중간 (Medium)', '높음 (High)', '최상 (Epic)', '최대 부하 (Stress)')))
CONDITION_IDS = ['E0', 'U1', 'U2', 'U3', 'U4', 'U5'] + [f'L_{m}_{q}' for m in MAPS for q in OPTIONS]
CONDITION_STAGES = {name: stage for stage, name in enumerate(CONDITION_IDS)}
# Old command-line clients may still be used to inspect historical eight-condition runs.
CLIENT_STAGES = dict(CONDITION_STAGES, L_TOWER=6, L_CASTLE=7)
QUALITY_GROUPS = ('ViewDistance', 'AntiAliasing', 'Shadow', 'GlobalIllumination', 'Reflection',
                  'PostProcess', 'Texture', 'Effects', 'Foliage', 'Shading', 'Landscape')


def render_settings(plan, entry, calibrate=False):
    if entry.get('scene') == 'none' or entry.get('id') == 'E0':
        return dict(qualityLevel=None, screenPercentage=None, maxFPS=None)
    if entry.get('scene') == 'landscape_gpu':
        return dict(entry['graphics'])
    return dict(qualityLevel=3, screenPercentage=100, maxFPS=0 if calibrate else plan['maxFPS'])


def graphics_commands(settings):
    commands = [f'sg.{group}Quality {settings["qualityLevel"]}' for group in QUALITY_GROUPS]
    commands += ['r.VSync 0', f't.MaxFPS {settings["maxFPS"]}',
                 f'r.ScreenPercentage {settings["screenPercentage"]}', 'r.DynamicRes.OperationMode 0']
    return ','.join(commands)


def validate_graphics(profile, requested, width, height, headless=False):
    """Do not label a run Low/High if UE actually applied a different quality."""
    expected = {f'sg.{g}Quality': requested['qualityLevel'] for g in QUALITY_GROUPS}
    expected.update({'r.VSync': 0, 'r.DynamicRes.OperationMode': 0,
                     'r.ScreenPercentage': requested['screenPercentage'], 't.MaxFPS': requested['maxFPS']})
    actual = profile.get('graphics', {})
    mismatches = {key: dict(expected=value, actual=actual.get(key)) for key, value in expected.items()
                  if key not in actual or not math.isfinite(float(actual[key])) or abs(float(actual[key]) - value) > .001}
    if profile.get('smooth_frame_rate') or profile.get('fixed_frame_rate'):
        mismatches['frame_rate_mode'] = 'Smooth/fixed frame rate must be disabled'
    if not headless and (profile.get('viewport_width'), profile.get('viewport_height')) != (width, height):
        mismatches['viewport'] = dict(expected=[width,height], actual=[profile.get('viewport_width'),profile.get('viewport_height')])
    if mismatches:
        raise ValueError('Effective UE graphics differ from condition: ' + str(mismatches))
    return True
