"""Read finished batches from their local folders and compare recorded conditions."""
import copy
import hashlib
import json
import pathlib
import re

import run_all_models as base


def identifier(value):
    if not isinstance(value, str) or value in {'.', '..'} or not re.fullmatch(r'[A-Za-z0-9_.-]+', value):
        raise ValueError(f'Invalid batch or model identifier: {value!r}')
    return value


def read_finished_batch(directory):
    directory = pathlib.Path(directory).resolve()
    report = base.read_json(directory / 'summary.json')
    identifier(report['batch_id'])
    if not report.get('ended_utc') or report['status'] in {'Running', 'CalibratingWithoutLLM'}:
        raise ValueError(f'Batch has not ended: {directory}')
    report['batch_directory'] = str(directory)
    if not report.get('system_info') and (directory / 'system_info.json').is_file():
        report['system_info'] = base.read_json(directory / 'system_info.json')
    report['system_info_file'] = str(directory / 'system_info.json')
    expected = [condition['id'] for condition in report['plan']['conditions']]
    for model in report['models']:
        model_id = identifier(model['id'])
        model_directory = base.inside(directory, model_id)
        model['directory'] = str(model_directory)
        model['export_directory'] = str(model_directory / 'export')
        model.pop('workbook', None)
        if [condition['id'] for condition in model['conditions']] != expected:
            raise ValueError(f'Condition list differs from the recorded plan: {model_id}')
        for condition in model['conditions']:
            path = base.inside(directory, f"{model_id}/{identifier(condition['id'])}")
            condition['directory'] = str(path)
            condition['result_directory'] = str(path / 'requests')
            if condition.get('sent', 0) and not (path / 'requests/requests.jsonl').is_file():
                raise ValueError(f'Missing requests recorded as sent: {path}')
    return report


def pc_settings(report):
    snapshot = report.get('system_info') or {}
    windows = snapshot.get('windows') or {}
    return dict(pc_id=snapshot.get('pc_id'), gpus=snapshot.get('nvidia_gpus'),
                power_plans=windows.get('power_plans'), os=windows.get('os'),
                display_adapters=windows.get('display_adapters'))


def plan_settings(report, include_boxes=True):
    plan = copy.deepcopy(report['plan'])
    for key in ('calibrationResult', 'lastCalibrationReference', 'stageCountsStatus'):
        plan.pop(key, None)
    if not include_boxes:
        for condition in plan['conditions']:
            if condition.get('scene') == 'physics_boxes':
                condition.pop('boxes', None)
    return plan


def comparison_settings(report, model):
    calibration = report.get('calibration') or {}
    settings = dict(
        pc=pc_settings(report), plan=plan_settings(report),
        runtime=report.get('runtime_version'),
        runtime_files=report.get('runtime_files'),
        request_client=report.get('request_client_sha256'),
        ue=report.get('ue_module_sha256'),
        stage_counts=calibration.get('stage_counts'),
        fixture=bool(report.get('test_fixture')), development=bool(report.get('development_run')),
        null_rhi=bool(report.get('null_rhi')), payload=model.get('payload_export_sha256'))
    if not all((settings['pc']['pc_id'], settings['ue'], settings['request_client'],
                settings['runtime'], settings['stage_counts'])):
        settings['unconfirmed_batch'] = report['batch_id']
    return settings


def comparison_key(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def calibration_reference(directory, report):
    previous = read_finished_batch(directory)
    calibration = previous.get('calibration') or {}
    from load_scene import stage_counts
    counts = calibration.get('stage_counts')
    if not isinstance(counts, list) or len(counts) != 5 or counts != stage_counts(counts[-1]):
        raise ValueError('The reference batch has no valid saved box calibration')
    if (previous.get('test_fixture') or previous.get('null_rhi') or
            not calibration.get('no_llm_requests') or not calibration.get('completed_utc')):
        raise ValueError('The reference needs a completed real UE-only calibration')
    if not pc_settings(report)['pc_id'] or pc_settings(previous) != pc_settings(report):
        raise ValueError('The reference PC, driver, OS or power settings differ')
    if previous.get('ue_module_sha256') != report['ue_module_sha256']:
        raise ValueError('The reference uses a different UE benchmark build')
    if plan_settings(previous, include_boxes=False) != plan_settings(report, include_boxes=False):
        raise ValueError('The reference experiment settings differ')
    return dict(stage_counts=counts, batch_id=previous['batch_id'],
                original_batch_id=calibration.get('physics_original_batch_id', previous['batch_id']),
                completed_utc=calibration['completed_utc'])
