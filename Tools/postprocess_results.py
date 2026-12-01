"""Export snapshots without writing to benchmark matrices or existing exports."""
import argparse
import ctypes
import os
import pathlib
import re
import subprocess
import sys

from batch_results import comparison_key, comparison_settings
from build_dialogue_review import update
from dialogue_judge_csv import write_csv
from dialogue_review import load, read_batches
from export_matrix import build_data
from export_only import assemble_comparison
from merge_dialogue_review import MEASURED, discover, seed_settings
from result_layout import bind_snapshot, copy_file, layout, result_lock, save_json
from result_todo import update_todo
from xlsx_report import write_comparison, write_model

CLIENT = 'e69b7c6791609c417effed0cd47255127d347f81cb4b26dcebc0f443c7a42cda'
SEEDS = {'mainseedbase': 1001, 'warmupseedbase': 9001, 'speedprobeseedbase': 9101, 'retryseedoffset': 10000}
CATALOG = ('모델', '모델 ID', '배치ID', '완료 조건 수', '완료 조건/전체', '대표 여부', '제외 여부', '사유',
           '원자료 경로', '모델 Excel')


def matrix_alive():
    if os.name != 'nt':
        return True
    command = """$ErrorActionPreference='Stop'
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
      Where-Object { $_.CommandLine -like '*run_matrix.py*' -and
                    ($_.CommandLine -like '*--measured*' -or $_.CommandLine -like '*--project-root*') } |
      ForEach-Object { $_.ProcessId }
    """
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return True
    return result.returncode != 0 or bool(result.stdout.strip())


def marker_alive(marker):
    if os.name != 'nt' or not marker.is_file():
        return None
    try:
        pid, created = map(int, marker.read_text().split())
    except (OSError, ValueError):
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = (ctypes.c_void_p, *(ctypes.POINTER(ctypes.c_uint64),)*4)
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x101000, False, pid)
    if not handle:
        return False if ctypes.get_last_error() == 87 else None
    try:
        times = [ctypes.c_uint64() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            return None
        return times[0].value == created and kernel.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel.CloseHandle(handle)


def plan_key(plan):
    return {key: ([{k: v for k, v in condition.items() if k != 'boxes'} for condition in value]
                  if key == 'conditions' else value)
            for key, value in plan.items() if key not in {
                'calibrationResult', 'lastCalibrationReference', 'stageCountsStatus'}}


def status_records(root, recover, stopped):
    running = None
    for path in sorted((root/'Saved/BenchmarkMatrices').glob('*/summary.json')):
        raw = load(path)
        if raw.get('status') == 'CalibrationCompleted':
            continue
        terminal = bool(raw.get('ended_utc'))
        recovered = not terminal and path.parent.name == stopped
        if recover and not terminal and not recovered:
            alive = marker_alive(root/'Saved/ResultsPostprocess/processes'/f'{path.parent.name}.txt')
            if alive is None:
                if running is None:
                    running = matrix_alive()
                alive = running
            recovered = not alive
        if recovered:
            raw['status'] = 'Interrupted'
            raw['detail'] = '실행 종료 후 복구한 원자료. 미기록 요청은 미실행.'
            for model in raw['models']:
                for condition in model['conditions']:
                    if condition['status'] in {'Pending', 'Benchmarking', 'Preparing'}:
                        condition.update(status='Interrupted', detail=raw['detail'])
        report = bind_snapshot(path.parent, raw)
        yield report, terminal or recovered


def current_reason(report, model, plan):
    client = str(report.get('request_client_sha256', '')).lower()
    if report.get('ablation'):
        # 본측정 대표 Excel을 대체하지 않도록 대조 측정 배치는 항상 제외한다(Excel은 '이전' 폴더에 생성).
        return 'GBNF 대조 측정 배치'
    if client.startswith('6fc815cb'):
        return '시드 42 배치'
    if report.get('test_fixture') or report.get('development_run') or report.get('null_rhi'):
        return '가상 서버·개발 확인 배치'
    if client != CLIENT:
        return '현재 측정 클라이언트와 다름'
    if plan_key(report['plan']) != plan_key(plan):
        return '현재 16조건 계획과 다름'
    seeds = {name.lower(): value for name, value in seed_settings(report, model, {}).items()}
    if any(name in seeds and seeds[name] != value for name, value in SEEDS.items()):
        return '현재 시드 규칙과 다름'
    if not (report.get('system_info') or {}).get('pc_id'):
        return 'PC ID 미기록'
    return ''


def environment(report, model):
    settings = comparison_settings(report, model)
    return {k: v for k, v in settings.items() if k in ('pc', 'runtime', 'runtime_files', 'request_client', 'ue')}


def raw_signature(report, model):
    paths = [pathlib.Path(model['export_directory'])/name for name in ('manifest.json', 'cases.json')]
    for condition in model['conditions']:
        folder = pathlib.Path(condition['directory'])
        paths.extend(folder/name for name in ('requests/requests.jsonl', 'requests/attempts.jsonl',
            'requests/skipped_requests.jsonl', 'resources.jsonl', 'load/frames.jsonl'))
    observations = [(str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in paths if path.is_file()]
    code = [pathlib.Path(__file__).with_name(name).stat().st_mtime_ns
            for name in ('postprocess_results.py', 'export_matrix.py', 'xlsx_report.py')]
    return comparison_key(dict(model=model, files=observations, code=code, pc=report.get('system_info'),
                               calibration=report.get('calibration'), plan=report['plan'], state=report['status']
                               if report.get('ended_utc') or report['status'] == 'Interrupted' else None))


def cache_model(folder, report, model, force):
    target = folder/'exports'/report['batch_id']/model['id']
    target.mkdir(parents=True, exist_ok=True)
    book, cache = target/'results.xlsx', target/'cache.json'
    signature = raw_signature(report, model)
    old = load(cache) if cache.is_file() else {}
    if not force and old.get('signature') == signature and book.is_file():
        return book, old['metrics'], signature
    data = build_data(report, model)
    metrics = write_model(book, data)
    save_json(cache, {'signature': signature, 'metrics': metrics})
    return book, metrics, signature


def safe_name(label):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', label).strip(' .') or '모델'


def publish(root, paths, state, recover, stopped, force):
    plan = load(root/'Config/BenchmarkMatrix.json')
    listed = []
    for report, terminal in status_records(root, recover, stopped):
        for model in report['models']:
            reason = current_reason(report, model, plan)
            available = bool(terminal or model.get('ended_utc'))
            count = sum(c['status'] in MEASURED for c in model['conditions'])
            item = dict(report=report, model=model, reason=reason, count=count, available=available,
                        recency=(report.get('started_utc') or report['batch_id'], report['batch_id']))
            if available and reason not in {'시드 42 배치', '가상 서버·개발 확인 배치'}:
                item['cache'] = cache_model(state, report, model, force)
            listed.append(item)
    candidates = [item for item in listed if not item['reason'] and item['available']]
    current_host = (os.environ.get('COMPUTERNAME') or '').casefold()
    local = [item for item in candidates
             if not item['report']['system_info'].get('computer_name') or
             str(item['report']['system_info']['computer_name']).casefold() == current_host]
    for item in candidates:
        if item not in local:
            item['reason'] = '현재 컴퓨터와 다름'
    candidates = local
    reference = max(candidates, key=lambda item: item['recency'], default=None)
    selected = {}
    if reference:
        ref_report, ref_model = reference['report'], reference['model']
        ref_env = environment(ref_report, ref_model)
        compatible = [item for item in candidates if environment(item['report'], item['model']) == ref_env]
        calibrated = [item for item in compatible if (item['report'].get('calibration') or {}).get('stage_counts')]
        calibration_ref = max(calibrated, key=lambda item: item['recency'], default=None)
        box_counts = (calibration_ref['report'].get('calibration') or {}).get('stage_counts') if calibration_ref else None
        for item in candidates:
            report, model = item['report'], item['model']
            counts = (report.get('calibration') or {}).get('stage_counts')
            if environment(report, model) != ref_env:
                item['reason'] = '현재 PC·UE·추론 런타임과 다름'
            elif box_counts and counts and box_counts != counts:
                item['reason'] = '현재 상자 보정 수와 다름'
            elif model['id'] not in selected or (item['count'], item['recency']) > (
                    selected[model['id']]['count'], selected[model['id']]['recency']):
                selected[model['id']] = item
    folder = paths['measure']
    index = state/'published.json'
    previous = load(index) if index.is_file() else {}
    active, entries = {}, []
    for model_id, item in sorted(selected.items()):
        report, model = item['report'], item['model']
        book, metrics, signature = item['cache']
        label = safe_name(model['label'])
        if any(row['name'].casefold() == (label+'.xlsx').casefold() for row in active.values()):
            label = safe_name(f'{label} ({model_id})')
        name = label+'.xlsx'
        record = dict(name=name, batch=report['batch_id'], signature=signature)
        active[model_id] = record
        entries.append((report, model, metrics, folder/name))
    for model_id, old in previous.items():
        new = active.get(model_id)
        old_path = folder/old['name']
        if old_path.exists() and (not new or old['batch'] != new['batch'] or old['name'] != new['name']):
            archived = folder/'이전'/f"{old['batch']}_{old['name']}"
            if not archived.exists():
                copy_file(old_path, archived)
    for model_id, item in selected.items():
        record = active[model_id]
        target = folder/record['name']
        if force or previous.get(model_id) != record or not target.exists():
            copy_file(item['cache'][0], target)
    for old in previous.values():
        if not any(row['name'] == old['name'] for row in active.values()):
            (folder/old['name']).unlink(missing_ok=True)
    catalog = []
    for item in listed:
        report, model, reason = item['report'], item['model'], item['reason']
        representative = selected.get(model['id']) is item
        view = folder/active[model['id']]['name'] if representative else ''
        if not representative and 'cache' in item:
            view = folder/'이전'/f"{report['batch_id']}_{safe_name(model['label'])}.xlsx"
            if not view.exists() or item['cache'][0].stat().st_mtime_ns > view.stat().st_mtime_ns:
                copy_file(item['cache'][0], view)
        detail = reason or ('완료 조건 수 우선, 동률이면 최근 배치' if representative else
                            '대표보다 완료 조건이 적거나 오래된 배치' if item['available'] else '측정 중')
        catalog.append((model['label'], model['id'], report['batch_id'], item['count'],
                        f"{item['count']}/{len(model['conditions'])}", '대표' if representative else '',
                        '제외' if reason else '', detail, model['directory'], str(view) if view else ''))
    target = folder/'전체 모델 비교.xlsx'
    comparison_signature = comparison_key(dict(active=active, catalog=catalog))
    comparison_state = state/'comparison.json'
    old_comparison = load(comparison_state) if comparison_state.is_file() else {}
    if force or old_comparison.get('signature') != comparison_signature or not target.exists():
        groups, batches = assemble_comparison(entries, precomputed=True)
        write_comparison(target, groups, batches, catalog=(CATALOG, catalog))
        save_json(comparison_state, {'signature': comparison_signature})
    write_csv(folder/'측정 목록.csv', CATALOG, catalog)
    save_json(index, active)
    print(f'모델별 Excel {len(active)}개 · 배치/모델 목록 {len(catalog)}건')


def main(root, args):
    from team_outputs import wait_for_measurement, publish_measurements
    wait_for_measurement(root)
    with result_lock(root) as state:
        paths = layout(root)
        reports = dict(discover(root)[0])
        publish_measurements(root, paths, list(reports.items()), args.force)
        mapping = {}
        if reports:
            snapshot = read_batches(list(reports), snapshots=reports)
            mapping = update(root, paths, list(reports), snapshot, True, args.batch_size)['reviews']
        update_todo(root, paths, mapping)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument('--recover', action='store_true')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--stopped')
    parser.add_argument('--batch-size', type=int, default=50)
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error('--batch-size는 1 이상이어야 합니다.')
    try:
        main(args.root.resolve(), args)
    except (OSError, ValueError, KeyError) as error:
        print(f'Excel 자동 생성 실패: {error}', file=sys.stderr, flush=True)
        sys.exit(1)
