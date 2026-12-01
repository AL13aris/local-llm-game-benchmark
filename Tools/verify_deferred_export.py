"""Exercise selected-model raw collection and offline Excel export with fake observations."""
import contextlib
import copy
import io
import json
import pathlib
import shutil
import subprocess
import time
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

import batch_results
import collect_system_info
import export_only
import load_scene
import model_server
import run_all_models as base
import run_matrix

ROOT = pathlib.Path(__file__).resolve().parents[1]
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def workbook_contents(path):
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        book = ET.fromstring(archive.read('xl/workbook.xml'))
        sheets = [sheet.get('name') for sheet in book.findall('s:sheets/s:sheet', NS)]
        charts = [name for name in archive.namelist() if name.startswith('xl/charts/chart') and name.endswith('.xml')]
        first = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        values = {cell.get('r'): cell.findtext('s:v', namespaces=NS) for cell in first.findall('.//s:c', NS)}
        return sheets, charts, values


def main():
    folder = ROOT / 'Saved/Validation' / ('DeferredExport_' + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    scratch = folder / 'project'
    shutil.copytree(ROOT / 'Config', scratch / 'Config')
    (scratch/'Tools').mkdir()
    shutil.copyfile(ROOT/'Tools/run_condition.py', scratch/'Tools/run_condition.py')
    runtime = scratch/'fake-server.exe'
    ue = scratch/'fake-ue.exe'
    runtime.write_bytes(b'never launched')
    ue.write_bytes(b'never launched')
    registry = base.read_json(scratch/'Config/BenchmarkModels.json')
    registry.update(testFixture=True, models=registry['models'][:2])
    for model in registry['models']:
        file = scratch / model['relativePath']
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b'GGUF synthetic marker only')
        model.update(sizeBytes=file.stat().st_size, sha256='0'*64)
    base.save_json(scratch/'Config/BenchmarkModels.json', registry)
    pc = dict(pc_id='TEST_PC', windows={}, collection_status='Mocked')
    counts = [340, 680, 1020, 1360, 1700]
    visited = []
    original_hash = base.sha256
    original_save = base.save_json
    failed_live_saves = []

    def fail_live_summary_once(path, value):
        if path.name == 'summary.json' and not failed_live_saves and any(
                condition['status'] == 'Benchmarking'
                for model in value['models'] for condition in model['conditions']):
            failed_live_saves.append(path)
            raise PermissionError(13, 'simulated persistent summary replacement denial', str(path))
        return original_save(path, value)

    def hash_except_model(path, *args):
        if pathlib.Path(path).suffix.lower() == '.gguf':
            raise AssertionError('Whole model hashing is disabled')
        return original_hash(path, *args)

    class FakeServer:
        def __init__(self, *args):
            pass

        def start(self):
            return self

        def close(self):
            pass

    def prepare(args, root, model, file, version, registry, plan, directory, cancel):
        exported = directory/'export'
        exported.mkdir()
        base.save_json(exported/'cases.json', {'tasks': [
            dict(case={'caseID':'TEST'}, is_warmup=False, is_speed_probe=False)]})
        return exported, {}, []

    def condition(args, root, registry, plan, model, executable, arguments, exported,
                  config, directory, entry, cancel, server_owner):
        visited.append(model['id'])
        request_folder = directory/'requests'
        request_folder.mkdir()
        if entry['id'] == 'U1':
            entry.update(status='SkippedLowTPS', sent=0, succeeded=0, not_run=1, ended_utc=base.utc())
            return
        request = dict(planned_task_index=0, request_id='r', status='Succeeded', attempt_count=1,
                       llm_generation_succeeded=True, ready_s=0.3)
        attempt = dict(request_id='r', attempt_index=0, protocol_valid=True,
                       tps_server=20, ttft_client_s=0.0)
        for name, row in [('requests', request), ('attempts', attempt)]:
            (request_folder/f'{name}.jsonl').write_text(json.dumps(row)+'\n', encoding='utf-8')
        if not failed_live_saves:
            entry['status'] = 'Benchmarking'
            with patch.object(run_matrix.time, 'monotonic', return_value=time.monotonic() + 4):
                cancel()
        entry.update(status='Completed', sent=1, succeeded=1, not_run=0, ended_utc=base.utc())

    def calibration(*args, **kwargs):
        plan = args[2]
        for entry, count in zip(plan['conditions'][1:6], counts):
            entry['boxes'] = count
        return dict(stage_counts=counts, no_llm_requests=True, completed_utc=base.utc(), landscapes=[])

    def execute(model_id):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = run_matrix.main(['--project-root', str(scratch), '--model', model_id,
                                    '--verification-main-count', '1', '--no-export'])
        assert code == 0, output.getvalue()
        return pathlib.Path(next(line.split('=', 1)[1] for line in output.getvalue().splitlines()
                                 if line.startswith('MATRIX_DIRECTORY=')))

    with contextlib.ExitStack() as stack:
        for target, key, value in [
            (base, 'sha256', hash_except_model), (base, 'save_json', fail_live_summary_once),
            (base, 'check_unreal_closed', lambda: None),
            (base, 'assert_port_free', lambda port: None), (base, 'prepare_runtime', lambda *args: runtime),
            (run_matrix, 'module_path', lambda root: ue), (run_matrix, 'prepare_requests', prepare),
            (run_matrix, 'run_condition', condition), (load_scene, 'calibrate', calibration),
            (model_server, 'ModelServer', FakeServer), (collect_system_info, 'collect_system_info', lambda *args: pc),
            (subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(stdout='TEST', stderr=''))]:
            stack.enter_context(patch.object(target, key, value))
        stack.enter_context(patch.object(subprocess,'Popen',side_effect=AssertionError('No executable launches')))
        stack.enter_context(patch.dict('sys.modules', {'export_matrix': None, 'xlsx_report': None}))
        first, second = [execute(model['id']) for model in registry['models']]
    assert visited == [model['id'] for model in registry['models'] for _ in range(16)]
    assert len(failed_live_saves) == 1
    assert not list(first.rglob('*.xlsx')) and not list(second.rglob('*.xlsx'))
    first_report = batch_results.read_finished_batch(first)
    assert first_report['excel_mode'] == 'Deferred' and first_report['models'][0]['model_sha256'] is None
    assert first_report['models'][0]['excel_status'] == 'Deferred'
    with patch.object(batch_results, 'read_finished_batch', return_value=dict(first_report, test_fixture=False)):
        ref = batch_results.calibration_reference(first, first_report)
        assert ref['stage_counts'] == counts
        try:
            batch_results.calibration_reference(first, dict(first_report, system_info=dict(pc, pc_id='OTHER')))
        except ValueError:
            pass
        else:
            raise AssertionError('Cross-PC calibration was accepted')

    relocated = folder/'moved-batch'
    shutil.copytree(second, relocated)
    before = {str(path):original_hash(path) for run in [first, relocated] for path in run.rglob('*') if path.is_file()}
    combined = export_only.export_batches([first, relocated], folder/'combined')
    assert combined['status'] == 'Saved' and len(combined['comparison_groups']) == 1
    assert len(combined['comparison_groups'][0]['models']) == 2
    assert all(original_hash(pathlib.Path(path)) == digest for path, digest in before.items())
    model_file = pathlib.Path(combined['model_workbooks'][0])
    sheets, charts, cells = workbook_contents(model_file)
    assert len(sheets) == 7 and len(charts) == 12 and cells['K2'] == '20' and cells['L2'] == '0'
    assert 'K3' not in cells  # No measured TPS for U1, instead of an artificial zero.
    _, charts, _ = workbook_contents(pathlib.Path(combined['comparison']))
    assert len(charts) == 6

    different = folder/'different-counts'
    shutil.copytree(second, different)
    summary = base.read_json(different/'summary.json')
    summary['calibration']['stage_counts'] = [360, 720, 1080, 1440, 1800]
    for items in [summary['plan']['conditions'], summary['models'][0]['conditions']]:
        for entry, count in zip(items[1:6], summary['calibration']['stage_counts']):
            entry['boxes'] = count
    base.save_json(different/'summary.json', summary)
    split = export_only.export_batches([first, different], folder/'split')
    sheets, charts, _ = workbook_contents(pathlib.Path(split['comparison']))
    assert len(split['comparison_groups']) == 2 and len(charts) == 12 and '비교 기준' in sheets
    proof = dict(passed=True, selected_only=True, exporter_unavailable_during_measurement=True,
                 model_hash_called=False, original_data_unchanged=True, relocated_batch=True,
                 model_sheets=7, model_charts=12, same_group_charts=6, different_groups=2,
                 calibration_reference_checked=True, no_ue_or_llm_launched=True,
                 live_summary_error_did_not_abort_condition=True,
                 first_batch=str(first), second_batch=str(relocated), validation_folder=str(folder))
    base.save_json(folder/'verification.json', proof)
    base.save_json(ROOT/'Saved/Validation/deferred_export_20261103_results.json', proof)
    print(json.dumps(proof, ensure_ascii=False))


if __name__ == '__main__':
    main()
