"""Launch owned UE workloads; calibrate once without any LLM server or requests."""
import json
import math
import pathlib
import statistics
import subprocess
import sys
import time
import run_all_models as base
from run_condition import read_load_heartbeat
from matrix_plan import render_settings, graphics_commands, validate_graphics
from datetime import datetime
from ue_runtime import game_command, module_path
from landscape_guard import LandscapeGuard, LANDSCAPE_SKIP_STATUSES, mark_skipped


def start(args, root, plan, entry, directory, cancel, log, server=None, calibrate=False):
    load = directory / 'load'
    landscape = entry.get('scene') == 'landscape_gpu'
    landscape_settings = dict(plan['landscape'], **entry.get('landscape', {}))
    requested = render_settings(plan, entry, calibrate)
    entry['requested_graphics'] = requested
    graphics = graphics_commands(requested)
    map_name = landscape_settings['map'] if landscape else '/Engine/Maps/Entry'
    command = game_command(args, root, map_name+'?game=/Script/Benchmark.BenchmarkGameMode') + [
        '-windowed', '-nosplash', '-nop4', '-nosound', '-BenchmarkLoadOnly',
        f"-ResX={plan['width']}", f"-ResY={plan['height']}", f'-ExecCmds={graphics}',
        f"-BenchmarkLoadStage={entry['stage']}", f"-BenchmarkLoadCount={entry['boxes']}",
        f"-BenchmarkSpawnRate={plan['spawnPerSecond']}", f"-BenchmarkSettleSeconds={plan['settleSeconds']}",
        f'-BenchmarkLoadOutput={load}', f'-BenchmarkLoadStop={load/"STOP"}',
        f'-abslog={directory/"engine.log"}', '-BenchmarkLoadScreenshot']
    if landscape: command += ['-BenchmarkLandscape', f"-BenchmarkOverviewScale={landscape_settings['overviewScale']}"]
    if landscape:
        command.append(f"-BenchmarkSunYaw={landscape_settings.get('sunYaw',45)}")
    if landscape and 'camera' in landscape_settings:
        command.append('-BenchmarkCamera='+','.join(str(v) for v in landscape_settings['camera']))
    if landscape and 'cameraPick' in landscape_settings:
        command.append('-BenchmarkCameraPick='+','.join(str(v) for v in landscape_settings['cameraPick']))
    if landscape and landscape_settings.get('cameraLower'):
        command.append('-BenchmarkCameraLower')
    if calibrate:
        command += ['-BenchmarkCalibrate', f"-BenchmarkCalibrationStep={plan['calibration']['batchBoxes']}",
                    f"-BenchmarkCalibrationMaximum={plan['calibration']['maximumBoxes']}",
                    f"-BenchmarkCalibrationStepSettleSeconds={plan['calibration'].get('stepSettleSeconds',0)}",
                    f"-BenchmarkCalibrationWindowSeconds={plan['calibration'].get('windowSeconds',1)}"]
    if args.verification_headless: command += ['-nullrhi','-unattended']
    entry['engine_command'] = command
    engine = subprocess.Popen(command, cwd=str(root), stdout=log, stderr=subprocess.STDOUT, creationflags=base.HIDDEN)
    entry.update(engine_pid=engine.pid, status='Calibrating' if calibrate else 'PreparingScene')
    try:
        timeout = plan['calibration']['timeoutSeconds'] if calibrate else plan['loadSetupTimeoutSeconds']
        if landscape:
            timeout = min(timeout, landscape_settings.get('loadTimeoutSeconds',120))
        guard = LandscapeGuard(directory,landscape_settings) if landscape else None
        deadline = time.monotonic() + timeout
        while not (load/'READY').exists():
            cancel()
            if guard: guard.check()
            if (load/'FAILED').exists(): raise base.ModelProblem('CalibrationFailed', (load/'FAILED').read_text())
            if engine.poll() is not None:
                if engine.returncode == 0: raise base.BatchStop('UE scene window closed before readiness')
                raise base.ModelProblem('SceneProcessFailed',f'UE exited with {engine.returncode}; see engine.log (possible resource exhaustion)')
            if server is not None and server.poll() is not None: raise base.ModelProblem('ServerExited','Server stopped during scene setup')
            if time.monotonic() > deadline:
                detail = 'Map/streaming did not become ready before timeout'
                try: detail += ': '+json.dumps(read_load_heartbeat(load/'heartbeat.json')[0].get('loading',{}))
                except (OSError,ValueError): pass
                if guard:
                    guard.fail('SkippedLandscapeLoadTimeout',detail,dict(timeout_seconds=timeout))
                raise base.ModelProblem('SceneSetupTimeout',detail)
            time.sleep(.25)
        entry['load_profile'] = base.read_json(load/'load_profile.json')
        readiness = entry['load_profile'].get('loading_readiness',{})
        if not readiness.get('completed_before_requests') or readiness.get('busy') is not False or readiness.get('stable_seconds',0)+.01 < plan['settleSeconds']:
            raise base.ModelProblem('MapNotReady','UE has not confirmed stable map/asset/texture/shader loading completion')
        entry['map_ready_before_requests'] = True
        entry['graphics_verified'] = validate_graphics(entry['load_profile'], requested, plan['width'], plan['height'], args.verification_headless)
        heartbeat, _ = read_load_heartbeat(load/'heartbeat.json')
        if heartbeat['stage'] != entry['stage'] or not heartbeat['ready'] or (not calibrate and heartbeat['boxes'] != entry['boxes']):
            raise base.ModelProblem('LoadMismatch','Requested and actual scene differ')
        return engine
    except BaseException as error:
        stop(engine, directory, timeout=2 if getattr(error,'status',None) in LANDSCAPE_SKIP_STATUSES else 10)
        raise


def stop(engine, directory, timeout=10):
    load = directory/'load'
    load.mkdir(exist_ok=True)
    (load/'STOP').touch()
    try: engine.wait(timeout=timeout)
    except subprocess.TimeoutExpired: base.terminate_owned(engine)


def stage_counts(count):
    if type(count) is not int or not 5 <= count <= 100000:
        raise ValueError('Invalid calibrated count')
    return [math.ceil(count * stage / 5) for stage in range(1,6)]


def calibrate(args, root, plan, directory, cancel, reuse=None):
    if args.verification_headless:
        raise ValueError('Calibration requires actual rendering, not NullRHI')
    base.check_unreal_closed()
    result = dict(no_llm_requests=True, ue_module_sha256=base.sha256(module_path(root)))
    if reuse is None:
        physics = directory/'calibration_physics'
        physics.mkdir()
        entry = dict(stage=5, boxes=plan['calibration']['initialBoxes'], scene='physics_boxes')
        with (physics/'console.log').open('wb') as log:
            engine = start(args, root, plan, entry, physics, cancel, log, calibrate=True)
            try:
                profile = entry['load_profile']
                if profile['graphics']['t.MaxFPS'] != '0' or profile['calibration_stable_windows'] < 3 or profile['calibration_window_seconds']!=plan['calibration'].get('windowSeconds',1):
                    raise ValueError('Invalid uncapped calibration')
                counts = stage_counts(int(profile['target_boxes']))
                result.update(physics=entry, stage_counts=counts)
            finally: stop(engine, physics)
    else:
        counts = reuse['stage_counts']
        result.update(stage_counts=counts, physics_reused_from=reuse,
                      physics_original_batch_id=reuse['original_batch_id'])
    for condition, count in zip(plan['conditions'][1:6], counts):
        condition['boxes'] = count
    base.check_unreal_closed()
    result['landscapes'] = preflight_landscapes(args, root, plan, directory, cancel)
    result['completed_utc'] = base.utc()
    base.save_json(directory/'calibration.json',result)
    plan['calibrationResult'] = result
    if not all(scene['qualified'] or scene.get('status') in LANDSCAPE_SKIP_STATUSES for scene in result['landscapes']):
        raise base.ModelProblem('LandscapePreflightFailed','Landscape baseline metrics missing or STRESS GPU utilization below target. Inspect calibration.json.')
    return result


def summarize_baseline_gpu(samples, minimum_samples):
    """Count finite paired utilization/memory readings per device; missing is never zero."""
    devices = {}
    for sample in samples:
        for device in sample.get('gpu_devices') or []:
            uuid = device.get('uuid')
            if not isinstance(uuid,str) or not uuid: continue
            readings = devices.setdefault(uuid,[])
            utilization, memory = device.get('utilization_pct'), device.get('used_mib')
            if (type(utilization) not in (int,float) or not math.isfinite(utilization) or not 0<=utilization<=100
                or type(memory) not in (int,float) or not math.isfinite(memory) or memory<0): continue
            readings.append((utilization,memory))
    qualified = {uuid:values for uuid,values in devices.items() if len(values)>=minimum_samples}
    return dict(medians={uuid:statistics.median(u for u,_ in values) for uuid,values in qualified.items()},
                counts={uuid:len(values) for uuid,values in devices.items()},
                memory_peak=max((m for values in qualified.values() for _,m in values),default=None))


def preflight_landscapes(args, root, plan, directory, cancel, conditions=None):
    """Measure all options without LLM; only stress options have a GPU utilization gate."""
    results = []
    for condition in conditions or plan['conditions'][6:]:
        gpu = directory/('calibration_'+condition['id'])
        gpu.mkdir()
        entry = dict(condition)
        sampler = None
        with (gpu/'console.log').open('wb') as log:
            try:
                engine = start(args, root, plan, entry, gpu, cancel, log)
            except base.ModelProblem as error:
                if error.status not in LANDSCAPE_SKIP_STATUSES: raise
                mark_skipped(entry,error,plan['mainRequestsPerCondition'])
                entry.update(qualified=False,landscape_skip=base.read_json(gpu/'landscape_skip.json'))
                results.append(entry)
                base.save_json(directory/'landscape_preflight.json',results)
                print(f"LANDSCAPE_PREFLIGHT {entry['id']}: {entry['status']} — {entry['detail']}",flush=True)
                continue
            try:
                baseline_started = base.utc()
                baseline_clock = time.monotonic()
                seconds = plan['landscape']['qualificationSeconds']
                interval = plan['landscape'].get('qualificationSampleIntervalSeconds',.25)
                minimum_samples = plan['landscape'].get('minimumValidGpuSamples',10)
                command = [sys.executable,str(root/'Tools/collect_resources.py'),'--pid',str(engine.pid),
                    '--seconds',str(seconds),'--interval',str(interval),'--output',str(gpu/'resources.jsonl')]
                sampler = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, creationflags=base.HIDDEN)
                while sampler.poll() is None:
                    cancel()
                    if engine.poll() is not None: raise base.BatchStop('Landscape closed during qualification')
                    time.sleep(.2)
                baseline_ended = base.utc()
                baseline_elapsed = time.monotonic()-baseline_clock
                samples=base.rows(gpu/'resources.jsonl')
                telemetry = summarize_baseline_gpu(samples,minimum_samples)
                medians = telemetry['medians']
                entry['gpu_median_by_uuid'] = medians
                entry['gpu_valid_sample_counts_by_uuid'] = telemetry['counts']
                entry['minimum_valid_gpu_samples'] = minimum_samples
                requires_gpu = condition['requireGpuQualification']
                entry['gpu_target_percent'] = plan['landscape']['minimumMedianGpuPercent'] if requires_gpu else None
                metrics_valid = sampler.returncode == 0 and bool(medians)
                entry['qualified'] = metrics_valid and (not requires_gpu or max(medians.values()) >= entry['gpu_target_percent'])
                frames = [f for f in base.rows(gpu/'load/frames.jsonl') if f['ready'] and datetime.fromisoformat(baseline_started.replace('Z','+00:00')) <= datetime.fromisoformat(f['utc'].replace('Z','+00:00')) <= datetime.fromisoformat(baseline_ended.replace('Z','+00:00'))]
                elapsed = sum(f['frame_time_sum_s'] for f in frames)
                entry['qualified'] = entry['qualified'] and elapsed > 0 and telemetry['memory_peak'] is not None
                entry['ue_only_baseline'] = dict(fps=sum(f['frame_count'] for f in frames)/elapsed if elapsed else None,
                    gpu_median_by_uuid=medians, gpu_memory_peak_mib=telemetry['memory_peak'], seconds=seconds,
                    sample_interval_seconds=interval, minimum_valid_gpu_samples=minimum_samples,
                    gpu_valid_sample_counts_by_uuid=telemetry['counts'], resource_sample_count=len(samples),
                    started_utc=baseline_started, ended_utc=baseline_ended, elapsed_seconds=baseline_elapsed,
                    resources=str(gpu/'resources.jsonl'), frames=str(gpu/'load/frames.jsonl'), no_llm_requests=True)
                results.append(entry)
                base.save_json(directory/'landscape_preflight.json',results)
                print(f"LANDSCAPE_PREFLIGHT {entry['id']}: qualified={entry['qualified']} GPU={medians}",flush=True)
            finally:
                base.terminate_owned(sampler)
                stop(engine, gpu)
    return results
