"""Discover finished benchmark batches and assemble the final dialogue evaluation."""
import argparse
import hashlib
import json
import math
import pathlib
import statistics
import sys
from collections import defaultdict

from batch_results import comparison_key, comparison_settings
from result_layout import bind_snapshot, copy_file, layout, result_lock, stamp
from result_todo import update_todo
from dialogue_judge_csv import (BLIND, ERRORS, FINAL_CSV, SAMPLE, balanced_sample, read_csv, read_judge,
                                validation_summary, write_csv)
from dialogue_review import (FIELDS, LLM, THRESHOLDS, agreement, blind_row, identity, load,
                             on_time, prompt_sha256, ratio, read_batches)
from build_dialogue_review import update
from export_matrix import HEADERS, build_data
from xlsx_report import table, workbook
from team_results import scan, persist_audit, selected_reports

JUDGES = ('GPT', 'Claude')
MEASURED = {'Completed', 'CompletedWithFailures'}
SAMPLE_SEED = 48103


def discover(root):
    reports, audit = scan(root)
    persist_audit(root, audit)
    return reports, [(row['batch'], row['result']+': '+row['reason']) for row in audit if row['result'] != '포함']


def legacy_discover(root):
    reports, excluded = [], []
    for path in sorted((root / 'Saved/BenchmarkMatrices').glob('*/summary.json')):
        raw = load(path)
        if str(raw.get('request_client_sha256', '')).lower().startswith('6fc815cb'):
            excluded.append((raw['batch_id'], '이전 시드 42 측정 클라이언트'))
        elif raw.get('test_fixture') or raw.get('development_run') or raw.get('null_rhi'):
            excluded.append((raw['batch_id'], '검증 또는 개발 실행'))
        else:
            models = [model for model in raw.get('models', [])
                      if model.get('ended_utc') or raw.get('ended_utc') and model.get('status') == 'Finished']
            if models:
                raw['models'] = models
                reports.append((path.parent, bind_snapshot(path.parent, raw)))
    return reports, excluded


def stored_rows(path, header, rows, input_fields):
    """Refresh generated context, retain all researcher inputs including inactive IDs."""
    active = {str(row[0]): dict(zip(header, row)) for row in rows}
    previous, answers = {}, {}
    if path.exists():
        for line, row in read_csv(path, ('평가ID', *input_fields)):
            key = row['평가ID']
            votes = tuple(row[field] for field in input_fields)
            if key in previous or not key or any(value not in ('', 'O', 'X') for value in votes):
                raise ValueError(f'{path}:{line}: 연구자 파일의 평가ID 또는 O/X 값을 확인하세요.')
            previous[key] = row
            if key in active:
                for field, vote in zip(input_fields, votes):
                    active[key][field] = vote
                answers[key] = tuple(vote or None for vote in votes)
    merged = [(row, '현재') for row in active.values()]
    merged.extend((row, '이전') for key, row in previous.items() if key not in active)
    write_csv(path, (*header, '상태'), [(*[row.get(field) for field in header], status) for row, status in merged])
    return answers


def seed_settings(report, model, files):
    path = pathlib.Path(model['export_directory']) / 'manifest.json'
    if path.is_file():
        files[f"{model['id']}/export/manifest.json"] = hashlib.sha256(path.read_bytes()).hexdigest()
        source = load(path).get('settings', {})
    else:
        source = report.get('seed_schedule') or report['plan']
    return {key: value for key, value in source.items() if 'seed' in key.lower()}


def measurement_groups(reports, hashes):
    grouped, batches = {}, []
    for directory, report in reports:
        batch_id = report['batch_id']
        files = hashes[batch_id]
        for model in report['models']:
            model_id = model['id']
            settings = dict(model['_team_settings'])
            payload = settings.pop('payload')
            settings['seed_rules'] = seed_settings(report, model, files)
            # Unknown payloads may only be compared within their own batch.
            variant = payload or batch_id
            group = comparison_key(settings)[:12]
            batches.append((group, model_id, variant, batch_id, settings))
            key = group, model_id, variant
            item = grouped.setdefault(key, dict(conditions=defaultdict(list), ids=set(), batches=[]))
            item['report'] = report
            item['model'] = model
            item['batches'].append(batch_id)
            data = build_data(report, model)
            condition_map = {c['id']: c for c in data['conditions']}
            for raw_condition in model['conditions']:
                cid = raw_condition['id']
                item['conditions'][cid].append(condition_map[cid])
                path = pathlib.Path(raw_condition['directory'])
                for relative in ('requests/attempts.jsonl', 'requests/skipped_requests.jsonl',
                                 'resources.jsonl', 'load/frames.jsonl'):
                    source = path / relative
                    if source.is_file():
                        files[source.relative_to(directory).as_posix()] = hashlib.sha256(source.read_bytes()).hexdigest()
            for row in data['main']:
                yield key, item, dict(zip(data['headers'], row))
    yield None, grouped, batches


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def metric(rows, field, fn):
    values = [row[field] for row in rows if finite(row[field])]
    return fn(values) if values else None


def p95(values):
    ordered = sorted(values)
    return ordered[math.ceil(.95 * len(ordered)) - 1]


def classify(cid, middle, tail, fps, baseline, r5, r10):
    if middle is None or tail is None:
        time = None
    elif middle <= 5:
        time = 0 if tail <= 5 else 1
    elif middle <= 10:
        time = 1 if tail <= 10 else 2
    else:
        time = 2
    if cid in {'E0', 'U5'} or cid.endswith('STRESS'):
        frame = '판정 제외'
    elif baseline is not None and baseline < 55:
        frame = '장면 기준 미달'
    elif fps is None:
        frame = '측정 없음'
    else:
        frame = '충족' if fps >= 55 else '미달'
    fit = ('즉시 생성' if r5 is not None and r5 >= .9 else
           '사전 생성' if r10 is not None and r10 >= .9 else '미달' if r10 is not None else '자료 없음')
    if frame not in {'충족', '판정 제외'} or time is None or time == 2 or fit in {'미달', '자료 없음'}:
        final = '적용 어려움'
    elif time == 0 and fit == '즉시 생성':
        final = '즉시 생성 적용 가능'
    else:
        final = '사전 생성 전제 적용 검토'
    return ('측정 없음' if time is None else ('5초 이하', '5~10초', '10초 초과')[time], frame, fit, final)


def rate_rows(rows):
    sent = [row for row in rows if row['전송']]
    suitable = [row for row in sent if row['판정'] == '적합']
    return (
        ratio(sum(row[FIELDS[0]] == 'O' for row in sent), len(sent)),
        ratio(sum(row[FIELDS[1]] == 'O' for row in sent), len(sent)),
        ratio(len(suitable), len(sent)),
        *(ratio(sum(on_time(row['LLM 준비시간 (s)'], threshold) for row in suitable), len(sent))
          for threshold in THRESHOLDS),
    )


def enabled_models(root):
    path = root / 'Config/BenchmarkModels.json'
    return {model['id'] for model in load(path)['models'] if model.get('enabled', True)} if path.exists() else set()


def main(root, sample_size, batch_size=50):
    paths = layout(root)
    researcher, output = paths['research'], paths['final']
    metadata = load(paths['receive']/'평가자정보.json')
    reports, excluded = discover(root)
    if not reports:
        update_todo(root, paths, {})
        raise ValueError('집계 가능한 종료 배치가 없습니다. Saved/ResultsPostprocess/team-import.json을 확인하세요.')
    directories = [path for path, _ in reports]
    snapshot = read_batches(directories, snapshots=dict(reports))
    records, contexts, hashes, _, _ = snapshot
    correspondence = update(root, paths, directories, snapshot, append=True, batch_size=batch_size)
    mapping = correspondence['reviews']
    from team_reviews import collect, combine
    imported, import_errors, provenance = collect(root, mapping, records)
    ratings, reasons, errors, judge_info, missing = [], [], [], [], {}
    errors.extend(import_errors)
    for name in JUDGES:
        files = sorted((paths['receive']/name).glob('*.csv'))
        info = metadata.get(name, {})
        if files and not (str(info.get('model') or '').strip() and str(info.get('date') or '').strip()):
            raise ValueError(f'평가자정보.json에 {name} 모델 버전과 평가 날짜를 입력하세요.')
        rating, reason, issues = read_judge(files, mapping, name)
        rating, reason = combine(name, rating, reason, imported[name], issues)
        ratings.append(rating)
        reasons.append(reason)
        errors.extend(issues)
        judge_info.append((name, info.get('model'), info.get('date'), len(files)))
        todo = [blind_row(key, entry, contexts) for key, entry in mapping.items() if key not in rating]
        missing[name] = len(todo)
        if todo:
            folder = paths['send']/'재평가'
            day = stamp()[:8]
            previous = sorted(folder.glob(f'{name}_재평가_{day}_*.csv'))
            old = [tuple(row[field] for field in BLIND) for _, row in read_csv(previous[-1], BLIND)] if previous else []
            if old != todo:
                next_number = max((int(path.stem.rsplit('_', 1)[1]) for path in previous), default=0) + 1
                write_csv(folder/f'{name}_재평가_{day}_{next_number:03d}.csv', BLIND, todo)
    from build_dialogue_review import write_send_index
    write_send_index(root, paths['send'], mapping, ratings=dict(zip(JUDGES,ratings)))
    votes = {key: tuple(rating.get(key, (None, None)) for rating in ratings) for key in mapping}
    disputed = {key: tuple(a is not None and b is not None and a != b for a, b in zip(*pairs))
                for key, pairs in votes.items()}
    dispute_header = ('평가ID', '대사', '의뢰유형', '불일치 항목',
                      *(f'{name}_{field}' for name in JUDGES for field in (*FIELDS, '이유')), *FINAL_CSV[1:])
    adjudication = stored_rows(researcher/'연구자 판정.csv', dispute_header, (
        (key, mapping[key]['dialogue'], blind_row(key, mapping[key], contexts)[1],
         ', '.join(field for field, flag in zip(FIELDS, flags) if flag),
         *(value for i, pair in enumerate(votes[key]) for value in (*pair, reasons[i].get(key))), None, None)
        for key, flags in disputed.items() if any(flags)), FINAL_CSV[1:])
    selected, allocations = balanced_sample(mapping, votes, sample_size, SAMPLE_SEED)
    old_sample=researcher/'연구자 검증 표본.csv'
    if old_sample.exists():
        old_ids={row['평가ID'] for _,row in read_csv(old_sample,SAMPLE)
                 if row['평가ID'] in votes and votes[row['평가ID']][0]==votes[row['평가ID']][1]
                 and None not in votes[row['평가ID']][0]}
        updated=[]; selected=set()
        for model,context,candidates,count,ids_text in allocations:
            retained={key for key in old_ids if mapping[key]['input_id']==context and
                      any(r['model_id']==model for r in mapping[key]['requests'])}
            remaining=[key for key in ids_text.split(', ') if key and key not in retained]
            chosen=sorted(retained)+remaining[:max(0,count-len(retained))]
            selected.update(chosen)
            updated.append((model,context,candidates,len(chosen),', '.join(chosen)))
        selected=sorted(selected); allocations=updated
    research = stored_rows(researcher/'연구자 검증 표본.csv', (*BLIND, *SAMPLE[1:]),
                           ((*blind_row(key, mapping[key], contexts), None, None) for key in selected), SAMPLE[1:])
    adjudication, _ = combine('연구자',adjudication,{},imported['연구자'],errors)
    research, _ = combine('표본',research,{},imported['표본'],errors)
    from result_layout import save_json
    save_json(root/'Saved/ResultsPostprocess/team-review-provenance.json',provenance)
    decisions, pending = {}, set()
    for key, pairs in votes.items():
        final = adjudication.get(key, (None, None))
        flags = disputed[key]
        values = tuple(f if flag else a if a == b else None for a, b, f, flag in zip(*pairs, final, flags))
        if any(flag and f is None for flag, f in zip(flags, final)):
            pending.add(key)
        decisions[key] = ('미평가' if None in values else '부적합' if 'X' in values else '적합', *values)
    ids = {identity(request): key for key, entry in mapping.items() for request in entry['requests']}
    detail, by_group, restored = [], defaultdict(list), set()
    representatives = selected_reports(reports)
    active_sources = {(r['batch_id'], m['id']) for _,r in representatives for m in r['models']}
    for group_key, info, row in measurement_groups(representatives, hashes):
        if group_key is None:
            groups, sources = info, row
            break
        key = (row['배치 ID'], row['모델'], row['조건'], row['요청 ID'])
        if key in records:
            restored.add(key)
        evaluation_id = ids.get(key)
        verdict, korean, direction = decisions.get(evaluation_id, ('평가대상 아님', None, None))
        row.update({'평가ID': evaluation_id, '판정': verdict, FIELDS[0]: korean, FIELDS[1]: direction,
                    '전송': key in records})
        by_group[group_key, key[2]].append(row)
        if evaluation_id:
            info['ids'].add(evaluation_id)
        detail.append((*group_key, *row.values()))
    expected_records = {key for key in records if key[:2] in active_sources}
    if restored != expected_records:
        raise ValueError(f'모델별 내보내기에서 본 요청 {len(records.keys() - restored)}건을 연결하지 못했습니다.')
    target = output/'최종 결과.xlsx'
    if target.exists():
        copy_file(target, output/'이전'/f'최종 결과_{stamp()}.xlsx')
    for directory, report in reports:
        hashes[report['batch_id']]['summary.json'] = hashlib.sha256((directory/'summary.json').read_bytes()).hexdigest()
    write_result(target, groups, sources, by_group, detail, excluded, judge_info,
                 hashes, errors, ratings, votes, pending, decisions, research, allocations, root, sample_size)
    from team_outputs import publish_measurements
    publish_measurements(root, paths, reports)
    update_todo(root, paths, mapping, final_fresh=True)
    from team_outputs import final_todo
    final_todo(root, groups, missing, pending, research, errors)
    unmeasured = enabled_models(root) - {key[1] for key in groups if any(
        condition['status'] in MEASURED for conditions in groups[key]['conditions'].values() for condition in conditions)}
    print('재평가 필요:', ', '.join(f'{name} {missing[name]}건' for name in JUDGES))
    print(f'연구자 판정 대기: {len(pending)}건')
    print('측정 안 된 모델:', ', '.join(sorted(unmeasured)) or '-')
    print(output/'최종 결과.xlsx')
def write_result(path, groups, sources, by_group, detail, excluded, judge_info, hashes, errors,
                 ratings, votes, pending, decisions, research, allocations, root, sample_size):

    progress, summary, conditions = [], [], []
    for key, item in sorted(groups.items()):
        evaluation_ids = item['ids']
        expected = len(item['conditions'])
        completed = sum(any(c['status'] in MEASURED for c in runs) for runs in item['conditions'].values())
        evaluated = sum(decisions[e][0] != '미평가' for e in evaluation_ids)
        waiting = len(evaluation_ids & pending)
        sample_ids = {e for model, _, _, _, ids in allocations if model == key[1]
                      for e in ids.split(', ') if e in evaluation_ids}
        sample = list(validation_summary(sorted(sample_ids), votes, research, FIELDS))
        sample_wait = sum(None in research.get(e, (None, None)) for e in sample_ids)
        complete = completed == expected and evaluated == len(evaluation_ids) and sample_wait == 0
        progress.append((*key, completed, expected, len(evaluation_ids), evaluated,
                         len(evaluation_ids)-evaluated, waiting, sample_wait, '완료' if complete else '미완료',
                         sum(c['status'] in {'Skipped','Ineligible'} for cs in item['conditions'].values() for c in cs),
                         sum(c['status'] in {'Pending','NotRun'} for cs in item['conditions'].values() for c in cs),
                         sum(c['status'] not in MEASURED|{'Skipped','Ineligible','Pending','NotRun'}
                             for cs in item['conditions'].values() for c in cs)))
        all_rows = []
        for cid, runs in item['conditions'].items():
            rows = by_group[key, cid]
            all_rows.extend(rows)
            llm = [row for row in rows if row['대사 출처'] in LLM]
            tps = metric(rows, '첫 시도 유효 TPS', statistics.median)
            ttft = metric(rows, '첫 시도 유효 TTFT (s)', statistics.mean)
            middle = metric(llm, 'LLM 준비시간 (s)', statistics.median)
            tail = metric(llm, 'LLM 준비시간 (s)', p95)
            fps = metric(rows, '샘플 구간 UE FPS', statistics.mean)
            memory = metric(rows, 'GPU 전체 메모리 최대 (MiB)', max)
            baselines = [c['baseline'].get('fps') for c in runs]
            baseline = min((v for v in baselines if finite(v)), default=None)
            _, _, suitable, *ontime = rate_rows(rows)
            verdict = list(classify(cid, middle, tail, fps, baseline, ontime[2], ontime[3]))
            unreviewed = sum(row['전송'] and row['판정'] == '미평가' for row in rows)
            if unreviewed or any(c['status'] not in MEASURED for c in runs):
                verdict[-1] = '판정 보류'
            conditions.append((*key, cid, sum(row['전송'] for row in rows), tps, ttft, middle, tail,
                               fps, baseline, memory, suitable, *ontime,
                               *verdict, unreviewed, '잠정' if unreviewed else '평가 완료',
                               ', '.join(str(c.get('boxes', c.get('box_count', '미수집'))) for c in runs),
                               ', '.join(c['status'] for c in runs)))
        kappas = [row[-1] for row in agreement(ratings, ('GPT', 'Claude'), sorted(evaluation_ids))]
        summary.append((*key, *rate_rows(all_rows)[:3], *kappas, *(row[-1] for row in sample),
                        '완료' if complete else '평가 진행 중'))
    for model in sorted(enabled_models(root) - {key[1] for key in groups}):
        progress.append((None, model, None, 0, None, 0, 0, 0, 0, 0, '미완료',0,None,0))
        summary.append((None, model, None, *(None,)*8, '평가 진행 중'))
    keys = ('설정 그룹', '모델 ID', '요청 구성 구분')
    def pc_values(key):
        item = groups.get(tuple(key))
        return (item['report']['_team']['pc_id'], item['report']['_team']['alias']) if item else ('미수집', '미수집')
    with workbook(path) as book:
        percent = book.add_format({'num_format': '0.00%'})
        table(book, '진행 현황', (*keys, '측정 완료 조건 수', '전체 조건 수', '고유 대사 수', '평가 완료 수',
                               '미평가 수', '연구자 판정 대기', '연구자 표본 검증 대기', '상태',
                               '제외 조건 수','미실행 조건 수','부분·오류 조건 수','PC ID', 'PC 별칭'),
              [(*row,*pc_values(row[:3])) for row in progress])
        model_sheet = table(book, '모델별 요약', (*keys, '한국어 정상률', '의뢰 방향 일치율', '의미 적합률',
                            '한국어정상 kappa', '의뢰방향 kappa', '연구자 일치율 (한국어정상)',
                            '연구자 일치율 (의뢰방향)', '연구자 일치율 (두 항목)', '평가 상태', 'PC ID', 'PC 별칭'),
                            [(*row,*pc_values(row[:3])) for row in summary])
        model_sheet.set_column(3, 5, 21, percent)
        model_sheet.set_column(8, 10, 24, percent)
        condition_sheet = table(book, '모델×조건 결과', (*keys, '조건', '전송한 본 요청 수', 'TPS 중앙값', 'TTFT 평균 (초)',
                                'T_ready 중앙값 (초)', 'T_ready p95 (초)', '생성 중 평균 FPS', 'UE 단독 사전 FPS',
                                'GPU 메모리 최대 (MiB)', '의미 적합률', *(f'R_on-time ({t}초)' for t in THRESHOLDS),
                                '시간 판정', '프레임 판정', '적합 판정', '최종 적용 수준', '미평가 요청 수', '평가 상태',
                                '실제 상자 수', '측정 상태', 'PC ID', 'PC 별칭'),
                                [(*row,*pc_values(row[:3])) for row in conditions],
                                ((20, 34),))
        condition_sheet.set_column(12, 16, 21, percent)
        table(book, '요청별 상세', (*keys, *HEADERS, '평가ID', '판정', *FIELDS, '전송', '통합 PC ID', 'PC 별칭'),
              [(*row,*pc_values(row[:3])) for row in detail])
        from team_outputs import extra_sheets
        extra_sheets(book, root, groups, conditions, summary, by_group)
        table(book, '평가 정보', ('평가자', '모델 버전', '평가 날짜', '입력 파일 수', '평가 지시문 SHA-256'),
              [(*row, prompt_sha256()) for row in judge_info], ((1, 34), (4, 70)))
        table(book, '측정 설정 그룹', (*keys, '배치 ID', '설정'), [
            (group, model, variant, batch_id, json.dumps(settings, ensure_ascii=False, sort_keys=True))
            for group, model, variant, batch_id, settings in sources], ((2, 68), (3, 42), (4, 90)))
        table(book, '원자료 해시', ('배치 ID', '상대 경로', 'SHA-256'),
              [(batch, filename, sha) for batch, files in hashes.items() for filename, sha in sorted(files.items())],
              ((0, 42), (1, 80), (2, 70)))
        table(book, '제외 배치', ('배치 ID', '이유'), excluded, ((0, 42), (1, 42)))
        table(book, '평가 오류', ERRORS, errors, ((1, 72), (4, 60)))
        table(book, '연구자 표본 배정', ('모델 ID', '입력 ID', '후보 수', '추출 수', '평가ID'),
              allocations, ((4, 70),))
        table(book, '판정 기준', ('항목', '기준'), [
            ('비율 분모', '전송한 본 요청 전체. 미평가나 실패는 의미 적합 및 R_on-time 분자에 포함되지 않음.'),
            ('시간', '중앙값 구간에서 시작하고 p95가 그 구간 상한을 넘으면 한 단계 하향. p95는 nearest rank.'),
            ('FPS', '요청별 생성 구간 FPS의 평균. UE 미실행 E0, U5와 STRESS는 제외. 여러 UE 단독 사전값 중 최저값 사용.'),
            ('TPS·TTFT', '형식 검증을 통과한 첫 시도만 사용. T_ready는 재시도 성공을 포함한 LLM 준비시간.'),
            ('최종 적용', '프레임 충족 또는 제외와 R_on-time 기준이 필요. 시간 판정과 적합 판정 중 낮은 적용 수준 채택.'),
            ('표본', f'모델×입력별 목표 {sample_size}개, 시드 {SAMPLE_SEED}. 부족하면 가능한 공통 개수까지 줄임.'),
        ], ((1, 100),))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument('--sample-size', type=int, default=5)
    parser.add_argument('--batch-size', type=int, default=50)
    args = parser.parse_args()
    if args.sample_size < 1 or args.batch_size < 1:
        parser.error('--sample-size와 --batch-size는 1 이상이어야 합니다.')
    try:
        root = args.root.resolve()
        from team_outputs import wait_for_measurement, state_status
        wait_for_measurement(root)
        state_status(root, '실행 중')
        with result_lock(root):
            main(root, args.sample_size, args.batch_size)
        state_status(root, '완료')
    except (ValueError, OSError, KeyError) as error:
        state_status(root, '실패', str(error)+' · Excel이 열려 있으면 닫고 재시도하세요.')
        print(f'합산 실패: {error}', file=sys.stderr)
        sys.exit(1)
