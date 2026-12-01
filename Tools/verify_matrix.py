"""Full 1,600-request fixture coverage plus a second low-speed model. Never paper performance."""
import hashlib
import json
import pathlib
import socket
import subprocess
import sys
import uuid
from datetime import datetime
import run_all_models as base
from matrix_plan import CONDITION_IDS

ROOT = pathlib.Path(__file__).resolve().parents[1]

def main():
    base.check_unreal_closed()
    folder = ROOT / 'Saved/Validation' / ('MatrixFixture_' + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    registry = base.read_json(ROOT / 'Config/BenchmarkModels.json')
    registry.update(testFixture=True, models=[])
    registry['runtimePlan']['launchPrefixArguments'] = [str(ROOT / 'Tools/fixture_batch_server.py')]
    for name, mode in [('fast', 'cold_then_fast'), ('slow', 'slow_gate')]:
        payload = b'GGUF' + json.dumps(dict(mode=mode)).encode()
        file = folder / (name + '.gguf')
        file.write_bytes(payload)
        registry['models'].append(dict(id='TEST_matrix_' + name, label='TEST_FIXTURE_' + name, enabled=True,
            relativePath=file.relative_to(ROOT).as_posix(), sizeBytes=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
            benchmarkConfig='Config/Models/E2B.json', quantization='TEST_NOT_A_MODEL'))
    registry_file = folder / 'registry.json'
    base.save_json(registry_file, registry)
    plan = base.read_json(ROOT / 'Config/BenchmarkMatrix.json')
    plan.update(settleSeconds=1, baselineSeconds=.1, spawnPerSecond=1000)
    plan['calibration']['enabled'] = False
    for stage, c in enumerate(plan['conditions'][1:6], 1): c['boxes'] = stage * 2
    plan_file = folder / 'plan.json'
    base.save_json(plan_file, plan)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    command = [sys.executable, str(ROOT / 'Tools/run_matrix.py'), '--registry', str(registry_file), '--plan', str(plan_file),
        '--server-exe', sys.executable, '--verification-headless', '--port', str(port), '--condition-timeout', '120', '--export']
    with (folder / 'console.log').open('w', encoding='utf-8') as output:
        result = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=900, creationflags=base.HIDDEN)
    console = (folder / 'console.log').read_text(encoding='utf-8')
    print(console, flush=True)
    assert result.returncode == 0, console
    summary_file = pathlib.Path(next(line.split('=', 1)[1] for line in console.splitlines() if line.startswith('MATRIX_SUMMARY=')))
    report = base.read_json(summary_file)
    assert report['test_fixture'] and report['development_run'] and report['null_rhi']
    first, second = report['models']
    assert first['excel_status'] == second['excel_status'] == 'Saved'
    assert sum(c['sent'] for c in first['conditions']) == 1600
    assert all(c['status'] == 'Completed' and c['sent'] == c['succeeded'] == 100 and c['warmups'] == c['probes'] == 3 for c in first['conditions'])
    assert all(c['status'] == 'SkippedLowTPS' and c['sent'] == 0 and c['not_run'] == 100 for c in second['conditions'])
    for model in report['models']:
        assert model['server_start_count']==1 and model['server_stopped_after_model']
        assert {c['server_pid'] for c in model['conditions']}=={model['server_pid']}
        assert all(c['cache_reset']['status']=='Verified' and c['request_cache_verified'] and c['server_retained_after_condition'] for c in model['conditions'])
        from export_matrix import build_data
        payload = build_data(report, model)
        assert len(payload['main']) == 1600
        assert {r[1] for r in payload['main']} == set(CONDITION_IDS)
        for c in model['conditions']:
            selected=[r for r in payload['main'] if r[1]==c['id']]
            assert len(selected)==100 and all(r[2:4]==[c['mapLabel'],c['optionLabel']] for r in selected)
            if c['stage']:
                assert c['graphics_verified'] and c['map_ready_before_requests']
                ready=c['load_profile']['loading_readiness']
                assert ready['completed_before_requests'] and not ready['busy'] and ready['stable_seconds']>=1
                ready_utc=datetime.fromisoformat(c['load_profile']['ready_utc'].replace('Z','+00:00'))
                for request in base.rows(pathlib.Path(c['result_directory'])/'requests.jsonl'):
                    assert datetime.fromisoformat(request['utc_started'].replace('Z','+00:00')) >= ready_utc
            if model==second:
                assert all(r[payload['headers'].index('첫 시도 유효 TPS')] is None for r in selected)
        for c in model['conditions']:
            assert c['owned_processes_stopped'] and c['resource_collection_status'] == 'Completed'
            assert base.sha256(pathlib.Path(c['result_directory']) / 'cases.json') == base.sha256(pathlib.Path(first['conditions'][0]['result_directory']) / 'cases.json') if model == first else True
            if c['id'] == 'E0':
                assert 'engine_pid' not in c and c['unreal_absent_before_requests'] and c['unreal_absent_after_requests']
            elif c['id'].startswith('L_'):
                assert c['load_profile']['landscapes'] > 0 and c['load_profile']['unique_meshes'] >= 50
            else:
                frames = base.rows(pathlib.Path(c['directory']) / 'load/frames.jsonl')
                assert any(f['ready'] and f['boxes'] == c['boxes'] and f['moving_bodies'] > 0 for f in frames)
    base.check_unreal_closed()
    base.assert_port_free(port)
    final = dict(passed=True, fixture_only=True, first_model_main_requests=1600, second_model_skipped_rows=1600,
        sixteen_conditions=True, map_option_columns=True, effective_graphics_verified=True, all_requests_after_map_ready=True,
        shared_payloads=True, actual_physics_motion=True, xlsx_export=True, server_once_per_model=True,
        all_conditions_cache_verified=True, summary=str(summary_file))
    base.save_json(ROOT / 'Saved/Validation/matrix_results.json', final)
    print(json.dumps(final), flush=True)

if __name__ == '__main__': main()
