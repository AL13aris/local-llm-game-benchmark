"""Read-only team batch discovery, provenance and representative selection."""
import copy
import hashlib
import json
import pathlib
import shlex
from collections import defaultdict

from batch_results import comparison_key, comparison_settings
from result_layout import bind_snapshot, save_json

CLIENT = 'e69b7c6791609c417effed0cd47255127d347f81cb4b26dcebc0f443c7a42cda'
MEASURED = {'Completed', 'CompletedWithFailures'}
SEEDS = {'mainseedbase': 1001, 'warmupseedbase': 9001, 'speedprobeseedbase': 9101, 'retryseedoffset': 10000}


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def hardware(info):
    win = info.get('windows') or {}
    return {'cpus': win.get('cpus'), 'ram': (win.get('computer') or {}).get('TotalPhysicalMemory'),
            'gpus': [{k: v for k, v in g.items() if k != 'driver_version'} for g in info.get('nvidia_gpus') or []]}


def case_context(case):
    # The original case ID is an identifier, not an evaluation context.
    return {k.lower(): v for k, v in case.items() if k.lower() not in {'caseid', 'merchantid'}}


def context_id(case):
    return 'ctx_' + comparison_key(case_context(case))[:24]


def model_settings(report, model):
    settings = comparison_settings(report, model)
    manifest = pathlib.Path(model['export_directory'])/'manifest.json'
    config = load(manifest).get('settings', {}) if manifest.is_file() else {}
    semantic = {k: v for k, v in config.items() if k.lower() not in {
        'endpoint','healthurl','slotsurl','modelfile','serverarguments','conditionid','environmentid'}}
    args=iter(shlex.split(config.get('serverArguments',''),posix=False))
    normalized=[]
    for arg in args:
        if arg in {'-m','--model','--slot-save-path','--host','--port'}:
            next(args,None)
        else: normalized.append(arg)
    semantic['server_arguments']=normalized
    settings['generation_settings'] = semantic
    settings['model_artifact'] = {k: model.get(k) for k in ('expected_model_sha256', 'model_sha256')}
    settings['pc']['pc_id'] = report['_team']['pc_id']
    settings['pc']['hardware'] = hardware(report.get('system_info') or {})
    settings['seed_rules'] = {k: v for k, v in config.items() if 'seed' in k.lower()}
    if not semantic or not settings.get('payload'):
        settings['unconfirmed_batch'] = report['batch_id']
    return settings


def scan(root):
    """All eligible snapshots feed stable evaluation IDs; only representatives feed metrics."""
    team = root/'결과/0_팀원자료'
    paths = sorted(set((root/'Saved/BenchmarkMatrices').glob('*/summary.json')) |
                   set(team.rglob('summary.json')))
    audit, candidates = [], []
    if team.exists():
        for owner in team.iterdir():
            if owner.is_dir() and not any(p.is_relative_to(owner) for p in paths) and any(owner.rglob('*.xlsx')):
                audit.append(dict(path=str(owner),alias=owner.name,batch='',pc_id='',status='',result='오류',
                                  reason='Excel만 있거나 summary.json 누락: 배치 원자료 전체가 필요합니다.'))
    for path in paths:
        alias = path.relative_to(team).parts[0] if path.is_relative_to(team) else '내 PC'
        row = dict(path=str(path.parent), alias=alias, batch=path.parent.name, pc_id='', status='', result='', reason='')
        audit.append(row)
        try:
            raw = load(path)
            row.update(batch=raw['batch_id'], status=raw.get('status', ''))
            if not raw.get('ended_utc') or raw.get('status') in {'Running', 'CalibratingWithoutLLM'}:
                row.update(result='대기', reason='미종료 배치: 측정 중 또는 강제 종료 확인 필요'); continue
            if raw.get('test_fixture') or raw.get('development_run') or raw.get('null_rhi'):
                row.update(result='제외', reason='가상 서버·개발 확인'); continue
            if raw.get('request_client_sha256') != CLIENT:
                row.update(result='제외', reason='측정 클라이언트 불일치 또는 시드 42'); continue
            report = bind_snapshot(path.parent, copy.deepcopy(raw))
            info = report.get('system_info') or {}
            original = info.get('pc_id')
            pc_id = original or 'UNKNOWN-'+comparison_key(str(path.parent.resolve()))[:12]
            report['_team'] = dict(pc_id=pc_id, original_pc_id=original, alias=alias,
                                   hardware=hardware(info), path=str(path.parent), check='확인' if original else 'PC ID 미수집: 확인 필요')
            row['pc_id'] = pc_id
            files = {'summary.json': digest(path)}
            for name in ('system_info.json', 'registry.json'):
                if (path.parent/name).exists(): files[name] = digest(path.parent/name)
            seen_requests = set()
            for model in report['models']:
                manifest = pathlib.Path(model['export_directory'])/'manifest.json'
                cases = pathlib.Path(model['export_directory'])/'cases.json'
                if any(c.get('sent', 0) for c in model['conditions']) and not (manifest.is_file() and cases.is_file()):
                    raise ValueError('전송 기록의 manifest.json/cases.json 누락: '+model['id'])
                if manifest.exists():
                    seeds = {k.lower(): v for k, v in load(manifest).get('settings', {}).items() if 'seed' in k.lower()}
                    if any(seeds.get(k) != v for k, v in SEEDS.items()):
                        raise ValueError('시드 규칙 미확인 또는 불일치: '+model['id'])
                if cases.exists():
                    actual = digest(cases)
                    if model.get('payload_export_sha256') and model['payload_export_sha256'] != actual:
                        raise ValueError('cases.json 해시가 배치 기록과 다름: '+model['id'])
                    model['payload_export_sha256'] = actual
                base = pathlib.Path(model['directory'])
                for f in sorted(base.rglob('*')):
                    if f.is_file() and f.suffix in {'.json', '.jsonl', '.txt'}:
                        files[f.relative_to(path.parent).as_posix()] = digest(f)
                for c in model['conditions']:
                    rp = pathlib.Path(c['result_directory'])/'requests.jsonl'
                    sent = 0
                    if rp.exists():
                        for line in rp.read_text(encoding='utf-8-sig').splitlines():
                            if not line.strip(): continue
                            req = json.loads(line)
                            identity = (model['id'], c['id'], req['request_id'])
                            if identity in seen_requests: raise ValueError('중복 요청 ID: '+str(identity))
                            seen_requests.add(identity)
                            if not (req.get('is_warmup') or req.get('is_speed_probe') or req.get('phase') in {'Warmup','SpeedProbe'} or req.get('request_sent') is False or req.get('attempt_count') == 0 or req.get('status')=='NotRun'):
                                sent += 1
                    if c.get('sent', 0) > sent: raise ValueError('전송 수보다 요청 원자료가 적음: '+c['id'])
            row['result'] = '읽기 완료'
            candidates.append((path.parent, report, comparison_key(files), row))
        except (ValueError, KeyError, OSError, TypeError) as e:
            row.update(result='오류', reason=str(e))
    # Identical IDs with different content are all quarantined, never first-wins.
    by_id = defaultdict(list)
    for candidate in candidates: by_id[candidate[1]['batch_id']].append(candidate)
    reports = []
    for batch, entries in by_id.items():
        if len({entry[2] for entry in entries}) > 1:
            for _, _, _, row in entries: row.update(result='충돌', reason='같은 배치 ID, 다른 원자료')
            continue
        directory, report, _, row = entries[0]
        row['result'] = '포함'
        reports.append((directory, report))
        for _, _, _, duplicate in entries[1:]: duplicate.update(result='중복', reason='동일 배치·동일 내용: 집계 제외')
    pc_variants = defaultdict(set)
    for _, r in reports: pc_variants[r['_team']['pc_id']].add(comparison_key(r['_team']['hardware']))
    for _, r in reports:
        meta = r['_team']; h = comparison_key(meta['hardware'])[:10]
        if len(pc_variants[meta['pc_id']]) > 1:
            meta.update(pc_id=meta['pc_id']+'-CHECK-'+h, check='동일 PC ID의 하드웨어 충돌: 확인 필요')
        for row in audit:
            if row['path']==meta['path']: row.update(pc_id=meta['pc_id'], reason=meta['check'] if meta['check']!='확인' else '')
    selected = {}
    for _, r in reports:
        for m in r['models']:
            settings = model_settings(r,m)
            key = comparison_key(settings)
            m['_team_settings'] = settings
            m['_team_key'] = (r['_team']['pc_id'], m['id'], key)
            rank = (sum(c['status'] in MEASURED for c in m['conditions']), r.get('started_utc',''), r['batch_id'])
            if m['_team_key'] not in selected or rank > selected[m['_team_key']][0]:
                selected[m['_team_key']] = (rank, r['batch_id'])
    for _, r in reports:
        for m in r['models']: m['_team_selected'] = selected[m['_team_key']][1] == r['batch_id']
    return reports, audit


def selected_reports(reports):
    return [(d, dict(r, models=[m for m in r['models'] if m['_team_selected']]))
            for d,r in reports if any(m['_team_selected'] for m in r['models'])]


def persist_audit(root, audit):
    target = root/'Saved/ResultsPostprocess/team-import.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    save_json(target, audit)
