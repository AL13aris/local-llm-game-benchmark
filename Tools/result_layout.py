"""Locations, locking and atomic publishing for human-readable results."""
import json
import msvcrt
import os
import pathlib
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

from atomic_files import replace_with_retry
from batch_results import identifier
from run_all_models import inside


def layout(root):
    base = root/'결과'
    (base/'0_팀원자료').mkdir(parents=True, exist_ok=True)
    paths = {key: base/name for key, name in zip(
        ('measure', 'send', 'receive', 'research', 'final'),
        ('1_측정결과', '2_평가보내기', '3_평가받기', '4_연구자확인', '5_최종결과'))}
    for folder in (*paths.values(), paths['measure']/'이전', paths['send']/'재평가',
                   paths['receive']/'GPT', paths['receive']/'Claude', paths['final']/'이전'):
        folder.mkdir(parents=True, exist_ok=True)
    metadata = paths['receive']/'평가자정보.json'
    if not metadata.exists():
        old = root/'Saved/DialogueReview/평가자정보.json'
        if old.is_file():
            copy_file(old, metadata)
        else:
            save_json(metadata, {name: {'model': '', 'date': ''} for name in ('GPT', 'Claude')})
    legacy = root/'Saved/DialogueReview'
    migration = root/'Saved/ResultsPostprocess/layout-v2.json'
    if not migration.exists():
        for name in ('GPT', 'Claude'):
            for old in sorted((legacy/'결과'/name).glob('*.csv')):
                target = paths['receive']/name/old.name
                if not target.exists():
                    copy_file(old, target)
        for name in ('연구자 판정.csv', '연구자 검증 표본.csv'):
            old, target = legacy/'연구자'/name, paths['research']/name
            if old.exists() and not target.exists():
                copy_file(old, target)
        migration.parent.mkdir(parents=True, exist_ok=True)
        save_json(migration, {'legacy_inputs_copied': True})
    return paths


def bind_snapshot(directory, report):
    directory = directory.resolve()
    identifier(report['batch_id'])
    report['batch_directory'] = str(directory)
    system_info = directory/'system_info.json'
    if not report.get('system_info') and system_info.is_file():
        report['system_info'] = json.loads(system_info.read_bytes())
    report['system_info_file'] = str(system_info)
    expected = [condition['id'] for condition in report['plan']['conditions']]
    for model in report['models']:
        model_path = inside(directory, identifier(model['id']))
        model.update(directory=str(model_path), export_directory=str(model_path/'export'))
        if [condition['id'] for condition in model['conditions']] != expected:
            raise ValueError(f"{model['id']}: 원자료 조건 목록이 계획과 다릅니다.")
        for condition in model['conditions']:
            folder = inside(model_path, identifier(condition['id']))
            condition.update(directory=str(folder), result_directory=str(folder/'requests'))
            if condition.get('sent', 0) and not (folder/'requests/requests.jsonl').is_file():
                raise ValueError(f'요청 원자료 누락: {folder}')
    return report


@contextmanager
def result_lock(root):
    folder = root/'Saved/ResultsPostprocess'
    folder.mkdir(parents=True, exist_ok=True)
    with (folder/'publish.lock').open('a+b') as stream:
        deadline = time.monotonic() + 180
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('다른 결과 후처리가 진행 중입니다. 잠시 후 다시 시도하세요.')
                time.sleep(.2)
        try:
            yield folder
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def stamp():
    return datetime.now().strftime('%Y%m%d_%H%M%S_%f')


def write_bytes(path, data):
    temporary = path.with_name(f'.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_bytes(data)
        replace_with_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_json(path, data):
    write_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))


def copy_file(source, target):
    temporary = target.with_name(f'.{uuid.uuid4().hex}.tmp')
    try:
        shutil.copyfile(source, temporary)
        replace_with_retry(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
