"""Model-major 16-condition benchmark: E0 + five physics loads + two maps x five graphics options."""
import argparse
import contextlib
import copy
import json
import math
import pathlib
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

import run_all_models as base
from run_condition import pick
from matrix_plan import CONDITION_IDS, OPTIONS, render_settings
from ue_runtime import export_command, module_path
from model_server import MODEL_SKIP_STATUSES
from landscape_guard import LANDSCAPE_SKIP_STATUSES, apply_preflight_skips, mark_skipped


# gbnf: 본측정과 같은 클라이언트. none: grammar를 빼고 생성 후 코드 검사를 하는 대조 측정 클라이언트.
CLIENT_SCRIPTS = {'gbnf': 'run_condition.py', 'none': 'run_condition_nogbnf.py'}


def validate_plan(plan):
    if type(plan.get('serverRestartPerCondition')) is not bool:
        raise ValueError('Specify the inference server lifetime')
    if plan.get('fullGPUOffloadRequired',True) is not True:
        raise ValueError('Measured model comparison requires full GPU layer offload')
    conditions = plan['conditions']
    if [c['id'] for c in conditions] != CONDITION_IDS:
        raise ValueError('Expected 16 conditions: E0,U1-U5,Tower/ Castle each LOW,MEDIUM,HIGH,EPIC,STRESS')
    if [c['stage'] for c in conditions] != list(range(len(CONDITION_IDS))) or conditions[0]['boxes'] != 0:
        raise ValueError('Invalid stage identifiers')
    counts = [c['boxes'] for c in conditions[1:6]]
    for condition in conditions[6:]:
        if condition['boxes'] != 0 or condition.get('scene') != 'landscape_gpu' or not .2 <= condition['landscape']['overviewScale'] <= 2:
            raise ValueError('Invalid landscape condition')
        settings = render_settings(plan, condition)
        option = condition['id'].rsplit('_',1)[1]
        stress = option == 'STRESS'
        expected_screen = (200 if condition['mapLabel'] == 'Tower' else 350) if stress else 100
        if condition['optionId'] != option or settings != dict(qualityLevel=min(OPTIONS.index(option),3), screenPercentage=expected_screen, maxFPS=0 if stress else 60):
            raise ValueError('Preset, quality, resolution or FPS policy mismatch: '+condition['id'])
        if condition.get('requireGpuQualification') is not stress:
            raise ValueError('Only STRESS conditions require GPU utilization >= target')
    for offset in (6,11):
        reference=conditions[offset]['landscape']
        if any(c['landscape'] != reference for c in conditions[offset:offset+5]):
            raise ValueError('Each map must use identical camera, lighting and assets across options')
    if any(type(n) is not int or not 1 <= n <= 100000 for n in counts) or counts != sorted(set(counts)):
        raise ValueError('Stage box counts must be increasing positive integers <= 100000')
    for key in ['mainRequestsPerCondition', 'warmupRequestsPerCondition', 'speedProbeRequestsPerCondition', 'spawnPerSecond', 'width', 'height']:
        if type(plan[key]) is not int or plan[key] < 1:
            raise ValueError('Invalid positive integer: ' + key)
    for key in ['minimumServerTPS', 'settleSeconds', 'baselineSeconds', 'maxFPS']:
        if not math.isfinite(plan[key]) or plan[key] <= 0:
            raise ValueError('Invalid positive number: ' + key)
    calibration, landscape = plan['calibration'], plan['landscape']
    if type(calibration['enabled']) is not bool or not 5 <= calibration['batchBoxes'] <= calibration['maximumBoxes'] <= 100000:
        raise ValueError('Invalid calibration bounds')
    if not calibration['batchBoxes'] <= calibration['initialBoxes'] <= calibration['maximumBoxes']:
        raise ValueError('Invalid initial calibration count')
    for key,low,high,default in [('stepSettleSeconds',0,120,0),('windowSeconds',.25,30,1)]:
        value=calibration.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
            raise ValueError('Invalid calibration timing: '+key)
    if type(landscape['qualificationSeconds']) not in (int,float) or not math.isfinite(landscape['qualificationSeconds']) or not 5 <= landscape['qualificationSeconds'] <= 300 or not 0 < landscape['minimumMedianGpuPercent'] <= 100:
        raise ValueError('Invalid GPU qualification')
    interval=landscape.get('qualificationSampleIntervalSeconds',.25)
    for key, low, high, default in [('loadTimeoutSeconds',15,600,120),('vramPressureRatio',.9,1,.98),('vramPressureSeconds',2,60,5)]:
        value=landscape.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
            raise ValueError('Invalid landscape loading guard: '+key)
    minimum_samples=landscape.get('minimumValidGpuSamples',10)
    if type(interval) not in (int,float) or not math.isfinite(interval) or not .1<=interval<=1:
        raise ValueError('Invalid GPU qualification sample interval')
    if type(minimum_samples) is not int or not 3<=minimum_samples<=math.floor(landscape['qualificationSeconds']/interval):
        raise ValueError('Invalid minimum valid GPU samples')


def patch_settings(config, **values):
    result = {k: v for k, v in config.items() if k.lower() not in {n.lower() for n in values}}
    return dict(result, **values)


def save_progress(directory, report, *, final=False):
    from benchmark_progress import save
    save(directory,report)
    report['updated_utc'] = base.utc()
    try:
        base.save_json(directory / 'summary.json', report)
    except OSError as error:
        if final:
            raise
        print(f'WARNING: Live summary save failed; will retry on the next update: {error}',
              file=sys.stderr, flush=True)
    lines = [f"# 모델별 {len(report['plan']['conditions'])}조건 벤치마크", '', f"상태: {report['status']}",
             f"조건당 본 요청: {report['plan']['mainRequestsPerCondition']}; 모델당 계획: {report['plan']['mainRequestsPerCondition'] * len(report['plan']['conditions'])}",
             f"개발 확인: {report['development_run']}; 가상 서버: {report['test_fixture']}", '',
             '| 모델 | 조건 | 상자 | 상태 | 본 요청 실행 | 성공 | 미실행 |', '|---|---|---:|---|---:|---:|---:|']
    for model in report['models']:
        for c in model['conditions']:
            lines.append(f"| {model['label']} | {c['label']} | {c['boxes']} | {c['status']} | {c.get('sent',0)} | {c.get('succeeded',0)} | {c.get('not_run',report['plan']['mainRequestsPerCondition'])} |")
    try:
        (directory / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    except OSError as error:
        print(f'WARNING: Markdown summary save failed: {error}', file=sys.stderr, flush=True)


def wait_process(process, deadline, cancel, dependencies=()):
    while process.poll() is None:
        cancel()
        for label, dependency in dependencies:
            if dependency is not None and dependency.poll() is not None:
                status = 'UnrealFailed' if label == 'Unreal' and dependency.returncode != 0 else label + 'Exited'
                raise base.ModelProblem(status, label + ' stopped before request completion')
        if time.monotonic() > deadline:
            raise base.ModelProblem('Timeout', 'Process watchdog expired')
        time.sleep(.2)
    return process.returncode


def prepare_requests(args, root, model, model_file, version, registry, plan, directory, cancel):
    config = base.read_json(base.inside(root, model['benchmarkConfig']))
    url = f'http://127.0.0.1:{args.port}'
    server_args = base.runtime_arguments(registry, model, model_file, args.port, root)
    slot_directory=directory/'slot_state'
    slot_directory.mkdir(exist_ok=True)
    server_args += ['--slot-save-path',slot_directory.relative_to(root).as_posix()+'/']
    config = patch_settings(config, bUseMock=False, bStream=True, bDevelopmentRun=not args.measured,
        modelID=model['id'], modelFile=str(model_file), runtimeVersion=version,
        serverArguments=subprocess.list2cmdline(server_args), endpoint=url + '/v1/chat/completions',
        healthURL=url + '/health', slotsURL=url + '/slots', totalRequestCount=plan['mainRequestsPerCondition'],
        warmupRequestCount=plan['warmupRequestsPerCondition'], speedProbeCount=plan['speedProbeRequestsPerCondition'],
        bEnableSpeedGate=True, minTokensPerSecond=plan['minimumServerTPS'],
        cooldownSeconds=plan.get('cooldownSeconds',0), bCachePrompt=False)
    if registry.get('testFixture'):
        config = patch_settings(config, cooldownSeconds=0, attemptTimeoutSeconds=3, requestTimeoutSeconds=10, idleTimeoutSeconds=5)
    config_path = directory / 'benchmark.json'
    base.save_json(config_path, config)
    export_dir = directory / 'export'
    command = export_command(args, root) + ['-nullrhi', '-nosound', '-unattended', '-nop4',
        '-nosplash', f'-BenchmarkConfig={config_path}', f'-BenchmarkExport={export_dir}',
        f'-abslog={directory / "export.log"}']
    with (directory / 'export.console.log').open('wb') as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, creationflags=base.HIDDEN)
        try:
            if wait_process(process, time.monotonic() + 120, cancel) != 0:
                raise base.ModelProblem('RequestExportFailed', 'UE C++ request export failed; see export.log')
        finally:
            base.terminate_owned(process)
    base.check_unreal_closed()
    tasks = base.read_json(export_dir / 'cases.json')['tasks']
    actual = sum(not t['is_warmup'] and not t['is_speed_probe'] for t in tasks)
    if actual != plan['mainRequestsPerCondition']:
        raise base.ModelProblem('RequestBudgetMismatch', str(actual))
    return export_dir, config, server_args


def inspect_condition(entry, expected):
    result = pathlib.Path(entry['result_directory'])
    requests = base.rows(result / 'requests.jsonl')
    main = [r for r in requests if not r.get('is_warmup') and not r.get('is_speed_probe')]
    events = base.rows(result / 'events.jsonl')
    reasons = [e.get('reason') for e in events if e.get('event') == 'RunFinished']
    entry.update(sent=len(main), succeeded=sum(r.get('llm_generation_succeeded', False) for r in main), not_run=expected - len(main),
                 warmups=sum(r.get('is_warmup', False) for r in requests), probes=sum(r.get('is_speed_probe', False) for r in requests))
    eligibility = result / 'eligibility.json'
    if eligibility.is_file():
        entry['eligibility'] = base.read_json(eligibility)
    if reasons and reasons[-1] in ['SkippedLowTPS', 'PreflightFailed', 'PreflightMetricsUnavailable']:
        skipped = base.rows(result / 'skipped_requests.jsonl')
        entry['status'] = reasons[-1] if len(main) == 0 and len(skipped) == expected else 'IncompleteResults'
    elif reasons and reasons[-1] == 'Completed' and len(main) == expected:
        entry['status'] = 'Completed' if entry['succeeded'] == expected else 'CompletedWithFailures'
    else:
        entry['status'] = 'IncompleteResults'


def run_condition(args, root, registry, plan, model, executable, server_args, export_dir, config, directory, entry, cancel, server_owner=None):
    base.check_unreal_closed()
    entry.update(started_utc=base.utc(), status='Loading', result_directory=str(directory / 'requests'), directory=str(directory))
    server = engine = client = resources = None
    local_owner = None
    stack = contextlib.ExitStack()
    def log(name):
        return stack.enter_context((directory / name).open('wb'))
    try:
        from model_server import ModelServer
        if server_owner is None:
            local_owner=ModelServer(args,root,registry,model,executable,server_args,directory,entry,cancel).start()
            server_owner=local_owner
        server_owner.ready()
        server=server_owner.process
        entry.update(server_command=server_owner.command,server_pid=server.pid,model_alias_verified=True,
                     server_lifetime='per_condition' if local_owner else 'per_model',
                     server_log=str(server_owner.directory/'server.log'),
                     gpu_offload_verification=server_owner.record.get('gpu_offload_verification'))
        entry['cache_reset']=server_owner.reset()
        if entry['stage']:
            from load_scene import start
            engine = start(args, root, plan, entry, directory, cancel, log('engine.console.log'), server)
        count = plan['mainRequestsPerCondition'] + plan['warmupRequestsPerCondition'] + plan['speedProbeRequestsPerCondition']
        budget = args.condition_timeout or count * (pick(config, 'requestTimeoutSeconds', 300) + pick(config, 'idleTimeoutSeconds', 180) + pick(config, 'cooldownSeconds', 1)) + 120
        command = [sys.executable, str(root / 'Tools/collect_resources.py'), '--pid', str(server.pid),
            '--seconds', str(budget + plan['baselineSeconds'] + 30), '--interval', '0.5',
            '--output', str(directory / 'resources.jsonl'), '--stop-file', str(directory / 'resources.stop')]
        if engine:
            command += ['--pid', str(engine.pid)]
        resources = subprocess.Popen(command, stdout=log('resources.log'), stderr=subprocess.STDOUT, creationflags=base.HIDDEN)
        entry.update(resources_pid=resources.pid, resource_scope='GPU whole device; process RAM working set')
        baseline_until = time.monotonic() + plan['baselineSeconds']
        while time.monotonic() < baseline_until:
            cancel()
            time.sleep(.1)
        if not engine:
            base.check_unreal_closed()
            entry['unreal_absent_before_requests'] = True
        command = [sys.executable, str(root / 'Tools' / CLIENT_SCRIPTS[args.output_constraint]), '--source', str(export_dir), '--model-id', model['id'],
            '--environment', entry['id'], '--condition-id', entry['condition_id'], '--output-directory', str(directory / 'requests'),
            '--stop-file', str(directory / 'STOP'), '--require-uncached']
        if args.measured:
            command.append('--measured')
        if engine:
            command += ['--load-pid', str(engine.pid), '--load-heartbeat', str(directory / 'load/heartbeat.json')]
        entry['request_client_command'] = command
        entry.update(status='Benchmarking', requests_started_utc=base.utc())
        client = subprocess.Popen(command, stdout=log('requests.console.log'), stderr=subprocess.STDOUT, creationflags=base.HIDDEN)
        entry['client_pid'] = client.pid
        wait_process(client, time.monotonic() + budget, cancel, [('Server', server), ('Unreal', engine)])
        entry['requests_ended_utc'] = base.utc()
        inspect_condition(entry, plan['mainRequestsPerCondition'])
        if client.returncode != 0:
            errors=[r.get('error') for r in base.rows(directory/'requests/attempts.jsonl')]
            if any(e in ('PromptCacheReuseDetected','PromptCacheMetricsUnavailable') for e in errors):
                raise base.ModelProblem('CacheVerificationFailed','Request cache reuse/metrics verification failed; see attempts.jsonl')
            raise base.ModelProblem('RequestClientFailed', f'Client exit code {client.returncode}; see requests.console.log')
        attempts=base.rows(directory/'requests/attempts.jsonl')
        valid=[a for a in attempts if a.get('protocol_valid')]
        entry['request_cache_verified']=bool(valid) and all(a.get('cache_tokens')==0 for a in valid)
        entry['cached_token_samples']=[a.get('cache_tokens') for a in valid]
        if not engine:
            base.check_unreal_closed()
            entry['unreal_absent_after_requests'] = True
    finally:
        (directory / 'STOP').touch()
        base.terminate_owned(client)
        if resources:
            (directory / 'resources.stop').touch()
            try:
                resources.wait(timeout=5)
            except subprocess.TimeoutExpired:
                base.terminate_owned(resources)
            entry['resource_collection_status'] = 'Completed' if resources.returncode == 0 else 'Failed'
        if engine:
            (directory / 'load/STOP').touch()
            try:
                engine.wait(timeout=10)
            except subprocess.TimeoutExpired:
                base.terminate_owned(engine)
        if local_owner:local_owner.close()
        stack.close()
        entry['server_retained_after_condition']=bool(server and not local_owner and server.poll() is None)
        entry['owned_processes_stopped'] = all(p is None or p.poll() is not None for p in (engine, client, resources)) and (not local_owner or server.poll() is not None)
        entry['ended_utc'] = base.utc()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument('--registry', type=pathlib.Path)
    parser.add_argument('--plan', type=pathlib.Path)
    parser.add_argument('--model', action='append', dest='models')
    parser.add_argument('--engine-root', default=r'C:\Program Files\Epic Games\UE_5.7')
    parser.add_argument('--server-exe')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--load-timeout', type=float, default=300)
    parser.add_argument('--condition-timeout', type=float, default=0)
    parser.add_argument('--download-missing', action='store_true')
    parser.add_argument('--measured', action='store_true')
    parser.add_argument('--check', action='store_true')
    export_mode = parser.add_mutually_exclusive_group()
    export_mode.add_argument('--no-export', dest='no_export', action='store_true', default=True)
    export_mode.add_argument('--export', dest='no_export', action='store_false',
                             help='Legacy inline Excel generation')
    parser.add_argument('--reuse-calibration', type=pathlib.Path, help='Use the box counts from a previous batch on this PC')
    parser.add_argument('--calibrate-only', action='store_true')
    parser.add_argument('--verification-headless', action='store_true')
    parser.add_argument('--verification-main-count', type=int)
    parser.add_argument('--output-constraint', choices=sorted(CLIENT_SCRIPTS), default='gbnf',
                        help='gbnf=본측정과 같은 문법 제약, none=grammar 제거 후 생성 후 코드 검사(대조 측정)')
    parser.add_argument('--ablation', help='대조 측정 표시. 지정한 배치는 본측정 대표 Excel 선정에서 제외된다')
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    registry = base.read_json(args.registry or root / 'Config/BenchmarkModels.json')
    plan = base.read_json(args.plan or root / 'Config/BenchmarkMatrix.json')
    if args.verification_main_count is not None:
        plan['mainRequestsPerCondition'] = args.verification_main_count
    validate_plan(plan)
    if args.output_constraint != 'gbnf' and not args.ablation:
        parser.error('--output-constraint none requires --ablation so the batch is kept out of the main results')
    fixture = registry.get('testFixture', False)
    if args.measured and (args.verification_headless or args.verification_main_count is not None or fixture):
        parser.error('Verification/fixture runs cannot be measured')
    if args.measured and plan['mainRequestsPerCondition'] != 100:
        parser.error('Measured runs require 100 main requests in every condition')
    if not 1 <= args.port <= 65535 or not math.isfinite(args.load_timeout) or args.load_timeout <= 0 or not math.isfinite(args.condition_timeout) or args.condition_timeout < 0:
        parser.error('Invalid port or timeout')
    models = base.validate_registry(root, registry, args.models)
    if not args.no_export:
        from export_matrix import export_model, export_comparison, find_spreadsheet_runtime
        spreadsheet = find_spreadsheet_runtime(root)
    if args.check:
        executable = pathlib.Path(args.server_exe) if args.server_exe else base.inside(root, registry['runtimePlan']['targetExecutable'])
        print(json.dumps(dict(runtime_ready=executable.is_file(), ue_runtime_ready=module_path(root).is_file(),
            excel_runtime_ready=None if args.no_export else True, model_hash_check=False,
            selected_models=[m['id'] for m in models], planned_main_all_models=plan['mainRequestsPerCondition'] * len(plan['conditions']) * len(models), conditions=plan['conditions'],
            main_per_condition=plan['mainRequestsPerCondition'], main_per_model=plan['mainRequestsPerCondition'] * len(plan['conditions'])), ensure_ascii=False, indent=2))
        for model in models:
            base.ensure_model(root, model, False, lambda: None, fixture)
        return 0 if executable.is_file() and module_path(root).is_file() else 2
    with base.batch_lock(root / 'Saved/BenchmarkBatches'):
        base.check_unreal_closed()
        base.assert_port_free(args.port)
        executable = base.prepare_runtime(root, registry, args.server_exe)
        v = subprocess.run([str(executable), *registry['runtimePlan'].get('launchPrefixArguments', []), '--version'], capture_output=True, text=True, errors='replace', timeout=30, creationflags=base.HIDDEN, check=True)
        version = (v.stdout + v.stderr).strip()
        batch_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + ('_matrix_' if args.output_constraint == 'gbnf' else '_matrix_nogbnf_') + uuid.uuid4().hex[:8]
        directory = root / 'Saved/BenchmarkMatrices' / batch_id
        directory.mkdir(parents=True)
        from collect_system_info import collect_system_info
        system_info = collect_system_info(root, args.engine_root)
        base.save_json(directory / 'system_info.json', system_info)
        print(f"PC_INFO={system_info['pc_id']} status={system_info['collection_status']}", flush=True)
        report = dict(batch_id=batch_id, status='Running', started_utc=base.utc(), development_run=not args.measured,
            system_info=system_info, system_info_file=str(directory / 'system_info.json'),
            test_fixture=fixture, null_rhi=args.verification_headless, plan=plan, runtime=str(executable), runtime_version=version,
            excel_mode='Deferred' if args.no_export else 'Inline',
            model_file_check='SizeAndGGUFHeaderOnly',
            request_client_sha256=base.sha256(root / 'Tools' / CLIENT_SCRIPTS[args.output_constraint]),
            output_constraint='gbnf' if args.output_constraint == 'gbnf' else 'none_postcheck',
            ablation=args.ablation,
            request_client_base_sha256=base.sha256(root / 'Tools/run_condition.py'),
            ue_module_sha256=base.sha256(module_path(root)),
            runtime_files=[dict(name=p.name, sha256=base.sha256(p)) for p in [executable, *executable.parent.glob('*.dll')]], models=[])
        for model in models:
            report['models'].append(dict(id=model['id'], label=model.get('label', model['id']), status='Pending',
                conditions=[dict(c, status='Pending', condition_id=batch_id + '_' + model['id'] + '_' + c['id']) for c in plan['conditions']]))
        base.save_json(directory / 'registry.json', registry)
        save_progress(directory, report)
        print('MATRIX_DIRECTORY=' + str(directory), flush=True)
        last_write = 0
        def cancel():
            nonlocal last_write
            if (directory / 'STOP').exists():
                raise base.BatchStop('User requested STOP')
            if time.monotonic() - last_write > 3:
                save_progress(directory, report)
                last_write = time.monotonic()
        try:
            if plan['calibration']['enabled']:
                from load_scene import calibrate
                report['status'] = 'CalibratingWithoutLLM'
                save_progress(directory, report)
                if args.reuse_calibration:
                    from batch_results import calibration_reference
                    reference = calibration_reference(args.reuse_calibration, report)
                    report['calibration'] = calibrate(args, root, plan, directory, cancel, reuse=reference)
                else:
                    report['calibration'] = calibrate(args, root, plan, directory, cancel)
                apply_preflight_skips(report['models'],report['calibration'],plan['mainRequestsPerCondition'])
                for model_entry in report['models']:
                    for target, source in zip(model_entry['conditions'], plan['conditions']): target['boxes'] = source['boxes']
                base.save_json(directory / 'resolved_plan.json', plan)
                report['status'] = 'Running'
            elif args.measured:
                raise ValueError('Measured runs require a fresh common UE-only calibration')
            if args.calibrate_only:
                report['status'] = 'CalibrationCompleted'
                return 0
            for model, entry in zip(models, report['models']):
                cancel()
                entry.update(status='Preparing', directory=str(directory / model['id']))
                model_dir = pathlib.Path(entry['directory'])
                model_dir.mkdir()
                owner=None
                try:
                    file, _ = base.ensure_model(root, model, args.download_missing, cancel, fixture)
                    entry.update(model_file=str(file), model_sha256=None,
                                 expected_model_sha256=model['sha256'], model_file_check='SizeAndGGUFHeaderOnly')
                    export_dir, config, server_args = prepare_requests(args, root, model, file, version, registry, plan, model_dir, cancel)
                    entry['export_directory'] = str(export_dir)
                    entry['payload_export_sha256'] = base.sha256(export_dir / 'cases.json')
                    if not plan['serverRestartPerCondition']:
                        from model_server import ModelServer
                        owner=ModelServer(args,root,registry,model,executable,server_args,model_dir,entry,cancel).start()
                    for condition in entry['conditions']:
                        cancel()
                        if condition['status'] in LANDSCAPE_SKIP_STATUSES:
                            print(f"{model['id']} / {condition['id']}: {condition['status']} (UE-only preflight)",flush=True)
                            continue
                        folder = model_dir / condition['id']
                        folder.mkdir()
                        print(f"{model['id']} / {condition['id']}: {plan['mainRequestsPerCondition']} main requests", flush=True)
                        try:
                            run_condition(args, root, registry, plan, model, executable, server_args, export_dir, config, folder, condition, cancel, server_owner=owner)
                        except (base.BatchStop, KeyboardInterrupt):
                            condition['status'] = 'Cancelled'
                            for pending in entry['conditions']:
                                if pending['status'] == 'Pending': pending['status'] = 'NotRunBatchCancelled'
                            entry['status'] = 'Cancelled'
                            raise
                        except base.ModelProblem as error:
                            condition.update(status=error.status, detail=str(error))
                            if error.status in LANDSCAPE_SKIP_STATUSES:
                                mark_skipped(condition,error,plan['mainRequestsPerCondition'])
                                condition['skip_scope']='model_condition_setup'
                                proof=folder/'landscape_skip.json'
                                if proof.is_file():condition['landscape_skip']=base.read_json(proof)
                            if error.status in MODEL_SKIP_STATUSES or error.status=='GPUOffloadVerificationFailed':
                                raise
                            if owner and error.status in ('ServerExited','ModelLoadFailed','CacheResetFailed','CacheVerificationFailed'):
                                raise
                            if error.status in ('UnrealExited', 'PortBusy'):
                                raise base.BatchStop(str(error)) from error
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            condition.update(status='ConditionExecutionError', detail=str(error))
                        print('  -> ' + condition['status'], flush=True)
                        save_progress(directory, report)
                    entry['status'] = 'Finished'
                except (base.ModelProblem, OSError, ValueError, subprocess.SubprocessError) as error:
                    status = error.status if isinstance(error, base.ModelProblem) else 'ModelPreparationFailed'
                    entry.update(status=status, detail=str(error))
                    for c in entry['conditions']:
                        if c['status'] == 'Pending':
                            c.update(status=status,detail=str(error),ended_utc=base.utc(),sent=0,
                                     not_run=plan['mainRequestsPerCondition'],gpu_offload_verification=entry.get('gpu_offload_verification'))
                finally:
                    if owner:owner.close()
                    entry['ended_utc']=base.utc()
                    if args.no_export:
                        entry['excel_status'] = 'Deferred'
                    else:
                        try:
                            entry['workbook'] = str(export_model(root, report, entry, spreadsheet))
                            entry['excel_status'] = 'Saved'
                        except Exception as error:
                            entry.update(excel_status='Failed', excel_error=str(error))
                        try:
                            report['comparison_workbook'] = str(export_comparison(root, report, directory, spreadsheet))
                            report['comparison_excel_status'] = 'Saved'
                        except Exception as error:
                            report.update(comparison_excel_status='Failed', comparison_excel_error=str(error))
                    save_progress(directory, report)
            report['status'] = 'Finished'
        except (base.BatchStop, base.ModelProblem, ValueError, OSError, KeyboardInterrupt) as error:
            report.update(status=error.status if isinstance(error, base.ModelProblem) else 'Cancelled', detail=str(error))
            for entry in report['models']:
                for c in entry['conditions']:
                    if c['status'] not in ('Completed', 'CompletedWithFailures', 'SkippedLowTPS', 'PreflightFailed', 'PreflightMetricsUnavailable') and not c.get('ended_utc'):
                        c['status'] = 'NotRunBatchCancelled' if c['status'] == 'Pending' else 'Cancelled'
        finally:
            report['ended_utc'] = base.utc()
            save_progress(directory, report, final=True)
        print('MATRIX_SUMMARY=' + str(directory / 'summary.json'), flush=True)
        accepted = {'Completed', 'SkippedLowTPS', *MODEL_SKIP_STATUSES, *LANDSCAPE_SKIP_STATUSES}
        measured_ok = report['status'] == 'Finished' and all(
            c['status'] in accepted for m in report['models'] for c in m['conditions'])
        excel_ok = args.no_export or (
            report.get('comparison_excel_status') == 'Saved' and
            all(m.get('excel_status') == 'Saved' for m in report['models']))
        return 0 if measured_ok and excel_ok else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (base.ModelProblem, RuntimeError, OSError, ValueError, KeyError) as error:
        print(type(error).__name__ + ': ' + str(error), file=sys.stderr)
        sys.exit(2)
