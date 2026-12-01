"""Build blind dialogue reviews and merge completed reviews into request-level results."""
import argparse
import hashlib
import itertools
import json
import math
import pathlib
import random
import re
import sys
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from atomic_files import replace_with_retry
from batch_results import read_finished_batch
from dialogue_judge_csv import (BLIND, ERRORS, FINAL_CSV, SAMPLE, balanced_sample, read_judge,
                                read_research, validation_summary, write_csv)
from review_workbook import worksheet
from xlsx_report import table, workbook
from team_results import context_id

LLM = {'LLMFirstAttempt', 'LLMAfterRetry'}
FIELDS = ('한국어정상', '의뢰방향')
REVIEW = ('평가 ID', '의뢰 유형', '품목', '대사', '숫자 포함', '방향 반대 의심', *FIELDS, '메모')
FINAL = tuple(f'최종판정_{field}' for field in FIELDS)
DIRECTIONS = {'fetch': 'Fetch — 상인이 물품을 구해 달라고 요청함',
              'sell': 'Sell — 상인이 물품을 사 가라고 권함'}
THRESHOLDS = (1, 3, 5, 10)
RULES = pathlib.Path(__file__).with_name('dialogue_review_rules.json')
PROMPT = pathlib.Path(__file__).with_name('dialogue_judge_prompt.txt')
CHUNK_SIZE = 200
CRITERIA = [
    (FIELDS[0], '문장이 끊기거나 깨진 단어가 없고 조사와 어미가 맞는 정상적인 한국어 문장이면 O, 아니면 X.', None, None),
    (FIELDS[1], 'Fetch는 상인이 물품을 구해 달라고 요청하고, Sell은 상인이 물품을 사 가라고 권하면 O, 아니면 X.', None, None),
]


def prompt_sha256():
    return hashlib.sha256(PROMPT.read_bytes()).hexdigest()


def blind_row(key, entry, contexts):
    direction, item = contexts[entry['input_id']]
    label, explanation = DIRECTIONS[direction].split(' — ', 1)
    return key, label, explanation, item, entry['dialogue']


def load(path):
    return json.loads(path.read_bytes())


def identity(row):
    return tuple(row[field] for field in ('batch_id', 'model_id', 'condition', 'request_id'))


def read_batches(directories, *, snapshots=None):
    records, contexts, hashes, groups, private = {}, {}, {}, set(), set()
    for directory in directories:
        directory = directory.resolve()
        report = read_finished_batch(directory) if snapshots is None else snapshots[directory]
        batch = report['batch_id']
        if batch in hashes:
            raise ValueError(f'Duplicate batch ID: {batch}')
        hashes[batch] = {}

        def raw(path):
            data = path.read_bytes()
            hashes[batch][path.relative_to(directory).as_posix()] = hashlib.sha256(data).hexdigest()
            return data

        if snapshots is None:
            raw(directory / 'summary.json')
        private.add(batch)
        for model in report['models']:
            model_id = model['id']
            private.update(str(model[key]) for key in ('id', 'label', 'name', 'display_name', 'displayName')
                           if model.get(key))
            cases_path = pathlib.Path(model['export_directory']) / 'cases.json'
            case_keys = {}
            if cases_path.is_file():
                for task in json.loads(raw(cases_path))['tasks']:
                    case = {k.lower(): v for k, v in task['case'].items()}
                    case_id = context_id(case)
                    if case['caseid'] in case_keys and case_keys[case['caseid']] != case_id:
                        raise ValueError('Same case ID has different contexts within one model')
                    case_keys[case['caseid']] = case_id
                    context = (case['questtype'].lower(), case['itemdisplayname'])
                    if contexts.setdefault(case_id, context) != context:
                        raise ValueError(f'Conflicting review context: {case_id}')
            for condition in model['conditions']:
                condition_id = condition['id']
                private.add(condition_id)
                if condition.get('label'):
                    private.add(condition['label'])
                groups.add((model_id, condition_id))
                path = pathlib.Path(condition['result_directory']) / 'requests.jsonl'
                if not path.is_file():
                    continue
                for line in raw(path).splitlines():
                    if not line.strip():
                        continue
                    request = json.loads(line)
                    if (request.get('is_warmup') or request.get('is_speed_probe') or
                            request.get('request_sent') is False or request.get('attempt_count') == 0 or
                            request.get('status') == 'NotRun' or request.get('phase') in {'Warmup', 'SpeedProbe'}):
                        continue
                    row = dict(batch_id=batch, model_id=model_id, condition=condition_id,
                               request_id=request['request_id'], input_id=case_keys.get(request['case_id'], request['case_id']),
                               seed=request.get('requested_seed'), source=request.get('source'),
                               dialogue=(request.get('dialogue') or '').strip(), ready_s=request.get('ready_s'))
                    key = identity(row)
                    if key in records:
                        raise ValueError(f'Duplicate request: {key}')
                    if row['source'] in LLM and (not row['dialogue'] or row['input_id'] not in contexts):
                        raise ValueError(f'Missing LLM dialogue or review context: {key}')
                    records[key] = row
    return records, contexts, hashes, groups, private


def occurrences(records):
    grouped = defaultdict(list)
    for key, row in sorted(records.items()):
        if row['source'] in LLM:
            grouped[row['input_id'], row['dialogue']].append(
                dict(zip(('batch_id', 'model_id', 'condition', 'request_id', 'seed'), (*key, row['seed']))))
    return grouped


def input_validation(sheet, column, last_row, values):
    if last_row:
        sheet.data_validation(1, column, last_row, column, values | {
            'ignore_blank': True, 'error_type': 'stop', 'error_message': '허용된 값을 입력하세요.'})


BINARY = {'validate': 'list', 'source': ['O', 'X']}


def check_output(path, batches):
    if any(path.resolve().is_relative_to(batch.resolve()) for batch in batches):
        raise ValueError('Choose an output path outside the source batches.')


def build(args, snapshot=None, previous=None):
    records, contexts, hashes, _, private = snapshot if snapshot is not None else read_batches(args.batches)
    grouped = occurrences(records)
    rules = load(args.rules)
    digit = re.compile(rules['digit_pattern'])
    # A fixed order before shuffling makes the same source set reproducible.
    keys = sorted(grouped)
    rng = random.Random(args.shuffle_seed)
    rng.shuffle(keys)
    registry = dict(previous.get('id_registry', {})) if previous else {}
    if previous:
        registry.update({key: [entry['input_id'], entry['dialogue']]
                         for key, entry in previous['reviews'].items()})
    old_ids = {tuple(pair): key for key, pair in registry.items()}
    if previous is None:
        ids = rng.sample(range(10000000, 100000000), len(keys))
    else:
        ids = []
        for pair in keys:
            key = old_ids.get(pair)
            if key is None:
                key = str(rng.randrange(10000000, 100000000))
                while key in registry:
                    key = str(rng.randrange(10000000, 100000000))
                registry[key] = list(pair)
            ids.append(int(key))
    rows, mapping = [], {}
    for review_id, (input_id, dialogue) in zip(ids, keys):
        direction, item = contexts[input_id]
        visible = (DIRECTIONS[direction], item, dialogue)
        for secret in sorted(private):
            if any(re.search(r'(?<![A-Za-z0-9_])' + re.escape(secret) + r'(?![A-Za-z0-9_])',
                             str(value), re.IGNORECASE) for value in visible):
                raise ValueError(f'Private identifier in evaluator-visible content for review {review_id}: {secret!r}')
        flags = ('표시' if digit.search(dialogue) else None,
                 '표시' if any(phrase in dialogue for phrase in rules['opposite_direction_phrases'][direction]) else None)
        rows.append((review_id, *visible, *flags))
        mapping[str(review_id)] = dict(input_id=input_id, dialogue=dialogue,
                                       requests=grouped[input_id, dialogue])
    check_output(args.output, args.batches)
    args.output.mkdir(parents=True, exist_ok=True)
    counts = Counter('llm' if row['source'] in LLM else 'fallback' if row['source'] == 'Fallback'
                     else 'failed' for row in records.values())
    correspondence = dict(version=3, shuffle_seed=args.shuffle_seed, prompt_sha256=prompt_sha256(),
                          created_utc=datetime.now(timezone.utc).isoformat(),
                          source_sha256=hashes, counts={key: counts[key] for key in ('llm', 'fallback', 'failed')},
                          reviews=mapping, contexts=contexts, context_schema=1)
    if previous is not None:
        correspondence['id_registry'] = registry
    private_output = getattr(args, 'private_output', args.output)
    private_output.mkdir(parents=True, exist_ok=True)
    target = private_output / '대사 평가_대응표.json'
    review_path = private_output / '대사 평가.xlsx'
    csv_path = args.output / '대사 평가.csv'
    chunks = args.output / '평가 CSV 분할'
    if any(path.exists() for path in (target, review_path, csv_path, chunks)):
        raise ValueError(f'Choose a new output folder to preserve existing reviews: {args.output}')
    temporary = target.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(correspondence, ensure_ascii=False, indent=2), encoding='utf-8')
        with workbook(review_path) as book:
            if previous is not None:
                prior_ids = set(old_ids.values())
                rows = [row for row in rows if str(row[0]) not in prior_ids]
            sheet = table(book, '평가', REVIEW, rows, ((1, 53), (3, 75), (8, 45)))
            entry = book.add_format({'bg_color': '#FFF4CF'})
            sheet.set_column(6, 7, 21, entry)
            sheet.set_column(8, 8, 45, entry)
            sheet.set_column(3, 3, 75, book.add_format({'text_wrap': True}))
            for column in range(6, 8):
                input_validation(sheet, column, len(rows), BINARY)
            criteria = table(book, '평가 기준', ('항목', '정의', 'O 판정 예시', 'X 판정 예시'),
                             CRITERIA, ((1, 85), (2, 42), (3, 42)))
            criteria.write(4, 1, '노란색 셀에 O/X와 메모를 입력하세요. 판단을 보류할 때는 공란으로 두세요.')
            criteria.write(5, 1, '자동 검사 표시는 판정 참고용입니다.')
            evaluator = table(book, '평가자', ('항목', '입력'), [('평가자 이름',), ('평가 날짜',)])
            evaluator.set_column(1, 1, 26, entry)
        csv_rows = [blind_row(key, entry, contexts) for key, entry in mapping.items()
                    if (entry['input_id'], entry['dialogue']) not in old_ids]
        write_csv(csv_path, BLIND, csv_rows)
        chunks.mkdir(exist_ok=True)
        chunk_size = getattr(args, 'batch_size', CHUNK_SIZE)
        for start in range(0, len(csv_rows), chunk_size):
            chunk = chunks / f'대사 평가_{start // chunk_size + 1:03d}.csv'
            write_csv(chunk, BLIND, csv_rows[start:start + chunk_size])
        replace_with_retry(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    print(review_path)
    print(target)
    print(csv_path)
    print(chunks)
    return correspondence


def cell_value(value):
    value = (value or '').strip()
    if not value:
        return None
    if value in {'O', 'X'}:
        return value
    raise ValueError(f'Invalid review value: {value!r}')


def answers(path, sheet, allowed, contexts=None):
    rows = iter(worksheet(path, sheet))
    headers = {value: key for key, value in next(rows).items()}
    fields = FIELDS if sheet == '평가' else FINAL
    expected = ['평가 ID', *fields]
    if not set(expected) <= headers.keys():
        raise ValueError(f'{path}: missing review columns: {set(expected) - headers.keys()}')
    result = {}
    for row in rows:
        review_id = row.get(headers['평가 ID'])
        values = tuple(cell_value(row.get(headers[field])) for field in fields)
        if not review_id and not any(value is not None for value in values):
            continue
        if review_id not in allowed or review_id in result:
            raise ValueError(f'{path}: unknown or duplicate evaluation ID: {review_id!r}')
        if contexts is not None:
            entry = allowed[review_id]
            if row.get(headers['대사']) != entry['dialogue']:
                raise ValueError(f'{path}: dialogue changed for evaluation ID {review_id}')
            direction, item = contexts[entry['input_id']]
            if (row.get(headers['의뢰 유형']), row.get(headers['품목']) or '') != (
                    DIRECTIONS[direction], item or ''):
                raise ValueError(f'{path}: review context changed for evaluation ID {review_id}')
        result[review_id] = values
    return result


def agreement(ratings, labels, ids):
    for i, j in itertools.combinations(range(len(ratings)), 2):
        for column, field in enumerate(FIELDS):
            pairs = [(ratings[i][key][column], ratings[j][key][column]) for key in ids
                     if key in ratings[i] and key in ratings[j] and
                     ratings[i][key][column] is not None and ratings[j][key][column] is not None]
            n = len(pairs)
            if not n:
                yield (labels[i], labels[j], field, 0, None, None)
                continue
            matched = sum(a == b for a, b in pairs)
            left, right = (Counter(values) for values in zip(*pairs))
            expected = sum(left[v] * right[v] for v in ('O', 'X'))
            kappa = (matched*n - expected) / (n*n - expected) if expected < n*n else None
            yield (labels[i], labels[j], field, n, matched / n, kappa)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def on_time(value, threshold):
    return type(value) in {int, float} and math.isfinite(value) and 0 <= value <= threshold


def merge(args):
    records, contexts, hashes, groups, _ = read_batches(args.batches)
    correspondence = load(args.mapping)
    if correspondence['version'] not in (2, 3):
        raise ValueError('Review format changed. Generate a new review workbook and correspondence.')
    if correspondence['source_sha256'] != hashes:
        raise ValueError('Source files differ from the correspondence. Use the original finalized batches.')
    mapping = correspondence['reviews']
    original = occurrences(records)
    restored = {(entry['input_id'], entry['dialogue']): entry['requests'] for entry in mapping.values()}
    if restored != original or len(restored) != len(mapping):
        raise ValueError('Correspondence does not cover each source request exactly once.')
    files = [path.resolve() for path in args.review]
    judge_metadata, reasons, errors = [], [], []
    ratings, labels = [], []
    if args.judge:
        if correspondence.get('prompt_sha256') != prompt_sha256():
            raise ValueError('Prompt hash differs from the correspondence. Generate a new CSV batch.')
        judge_files = defaultdict(list)
        versions = {}
        for name, version, filename in args.judge:
            if name not in {'GPT', 'Claude'} or not version.strip() or versions.setdefault(name, version) != version:
                raise ValueError('Specify GPT and Claude with one non-empty model version each.')
            path = pathlib.Path(filename).resolve()
            judge_files[name].append(path)
            files.append(path)
        if set(judge_files) != {'GPT', 'Claude'}:
            raise ValueError('Provide results for both GPT and Claude.')
        if len(set(files)) != len(files):
            raise ValueError('A judge result file was supplied more than once.')
        for name in ('GPT', 'Claude'):
            rating, reason, issues = read_judge(judge_files[name], mapping, name)
            ratings.append(rating)
            reasons.append(reason)
            errors.extend(issues)
            labels.append(f'{name} ({versions[name]})')
            judge_metadata.append((name, versions[name], ', '.join(str(path) for path in judge_files[name])))
    else:
        if len(set(files)) != len(files):
            raise ValueError('The same evaluator file was supplied more than once.')
        for i, path in enumerate(files, 1):
            ratings.append(answers(path, '평가', mapping, contexts))
            evaluator = {row.get('A'): row.get('B') for row in worksheet(path, '평가자')}
            labels.append(f"{i}. {evaluator.get('평가자 이름') or path.stem}")
    votes = {key: [rating.get(key, (None,) * len(FIELDS)) for rating in ratings] for key in mapping}
    disputed = {
        key: tuple(len(set(column) - {None}) > 1 for column in zip(*rows))
        for key, rows in votes.items()
    }
    disputed = {key: flags for key, flags in disputed.items() if any(flags)}
    finals = {}
    if args.adjudication:
        if args.adjudication.suffix.lower() == '.csv':
            finals = read_research(args.adjudication, FINAL_CSV, disputed)
        else:
            finals = answers(args.adjudication, '불일치', disputed)
    if args.judge:
        sampled, allocations = balanced_sample(mapping, votes, args.sample_size, args.sample_seed)
        research = (read_research(args.validation, SAMPLE, set(sampled)) if args.validation else {})
        validation = list(validation_summary(sampled, votes, research, FIELDS))
    decisions, disagreements = {}, []
    for key, rows in votes.items():
        consensus = tuple(column[0] if len(set(column)) == 1 else None for column in zip(*rows))
        if key in disputed:
            flags = disputed[key]
            final = finals.get(key, (None,) * len(FIELDS))
            if any(value is not None and not flag for flag, value in zip(flags, final)):
                raise ValueError(f'Only disputed items may be adjudicated: {key}')
            disagreements.append((key, mapping[key]['input_id'], mapping[key]['dialogue'],
                                  ', '.join(field for field, flag in zip(FIELDS, flags) if flag),
                                  *(value for row in rows for value in row), *final))
            consensus = tuple(value if flag else agreed for flag, value, agreed in zip(flags, final, consensus))
        verdict = '미평가' if None in consensus else ('부적합' if 'X' in consensus else '적합')
        decisions[key] = (verdict, *consensus)
    request_review = {identity(request): key for key, entry in mapping.items() for request in entry['requests']}
    details, by_group, by_model = [], defaultdict(list), defaultdict(set)
    for key, row in sorted(records.items()):
        review_id = request_review.get(key)
        verdict, korean, direction = decisions.get(review_id, ('평가대상 아님', None, None))
        details.append((*key, row['input_id'], row['seed'], row['source'], row['dialogue'], row['ready_s'],
                        verdict, korean, direction, review_id))
        by_group[key[1:3]].append((row, verdict, korean, direction))
        if review_id:
            by_model[key[1]].add(review_id)
    summaries = []
    for model, condition in sorted(groups):
        rows = by_group[model, condition]
        sent = len(rows)
        llm = sum(row['source'] in LLM for row, *_ in rows)
        fallback = sum(row['source'] == 'Fallback' for row, *_ in rows)
        suitable = [row for row, verdict, *_ in rows if verdict == '적합']
        positive = (sum(korean == 'O' for _, _, korean, _ in rows),
                    sum(direction == 'O' for _, _, _, direction in rows), len(suitable))
        summaries.append((model, condition, sent, llm, fallback, sent-llm-fallback,
                          sum(verdict == '미평가' for _, verdict, *_ in rows), len(suitable),
                          *(ratio(count, base) for count in positive for base in (sent, llm)),
                          *(ratio(sum(on_time(row['ready_s'], threshold) for row in suitable), sent)
                            for threshold in THRESHOLDS)))
    models = []
    for model in sorted({model for model, _ in groups}):
        unique = by_model[model]
        models.append((model, len(unique), *(sum(decisions[key][index] == 'X' for key in unique)
                                              for index in (1, 2))))
    check_output(args.output, args.batches)
    if args.output.resolve() in files or args.output.resolve() == args.mapping.resolve():
        raise ValueError('Output would overwrite a review input.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.judge:
        output_folder = args.output.parent
        adjudication_path = output_folder / '연구자 판정.csv'
        sample_path = output_folder / '연구자 검증 표본.csv'
        errors_path = output_folder / '평가 오류.csv'
        artifact_paths = {path.resolve() for path in (adjudication_path, sample_path, errors_path, args.output)}
        if artifact_paths & set(files):
            raise ValueError('An output would overwrite a judge result CSV.')
        protected = {path.resolve() for path in (args.mapping, args.adjudication, args.validation) if path}
        reuse = {path.resolve() for path, source in ((adjudication_path, args.adjudication),
                                                    (sample_path, args.validation))
                 if source and source.resolve() == path.resolve()}
        if (artifact_paths - reuse) & protected:
            raise ValueError('An output would overwrite a correspondence or researcher input.')
        adjudication_headers = ('평가ID', '대사', '의뢰유형',
                                *(f'{name}_{field}' for name in ('GPT', 'Claude') for field in (*FIELDS, '이유')),
                                *FINAL_CSV[1:])
        if adjudication_path.resolve() not in reuse:
            write_csv(adjudication_path, adjudication_headers, (
                (key, mapping[key]['dialogue'], blind_row(key, mapping[key], contexts)[1],
                 *(value for i, pair in enumerate(votes[key]) for value in (*pair, reasons[i].get(key))),
                 *finals.get(key, (None, None))) for key in disputed))
        if sample_path.resolve() not in reuse:
            write_csv(sample_path, (*BLIND, *SAMPLE[1:]),
                      ((*blind_row(key, mapping[key], contexts), *research.get(key, (None, None)))
                       for key in sampled))
        write_csv(errors_path, ERRORS, errors)
    with workbook(args.output) as book:
        table(book, '요청별', ('batch_id', 'model_id', 'condition', 'request_id', '입력 ID', '시드', '대사 출처',
                            '대사', 'LLM 준비시간 (ready_s)', '의미 적합 여부', *FIELDS, '평가 ID'),
              details, ((0, 40), (3, 36), (7, 75)))
        summary = table(book, '모델×조건 요약', ('model_id', 'condition', '전송한 본 요청 수', 'LLM 생성 수',
                        '기본 대사 수', '실패·시간초과 수', '미평가 수', '의미 적합 수',
                        *(f'{metric} ({base} 대비)' for metric in ('한국어 정상률', '의뢰 방향 일치율', '의미 적합률')
                          for base in ('전체 요청', 'LLM 생성')),
                        *(f'R_on-time ({threshold}초)' for threshold in THRESHOLDS)), summaries)
        percent = book.add_format({'num_format': '0.00%'})
        emphasis = book.add_format({'num_format': '0.00%', 'bold': True, 'bg_color': '#DDEBFA'})
        summary.set_column(8, 17, 23, percent)
        summary.set_column(16, 16, 23, emphasis)
        summary.write(0, 16, 'R_on-time (5초)', book.add_format(
            {'bold': True, 'bg_color': '#DDEBFA', 'text_wrap': True}))
        table(book, '모델별 요약', ('model_id', '고유 대사 수', '한국어정상 X (고유)', '의뢰방향 X (고유)'), models)
        if len(ratings) > 1:
            table(book, '평가자 일치도', ('평가자 A', '평가자 B', '평가 항목', '유효 쌍 수', '일치율', "Cohen’s kappa"),
                  list(agreement(ratings, labels, mapping))).set_column(4, 4, 21, percent)
            columns = ('평가 ID', '입력 ID', '대사', '불일치 항목', *(f'{label} / {field}' for label in labels for field in FIELDS), *FINAL)
            sheet = table(book, '불일치', columns, disagreements, ((2, 75),))
            for column in range(len(columns)-len(FINAL), len(columns)):
                sheet.set_column(column, column, 21, book.add_format({'bg_color': '#FFF4CF'}))
                input_validation(sheet, column, len(disagreements), BINARY)
        if args.judge:
            table(book, '평가 실행 정보', ('항목', '값'), [
                ('평가 지시문 SHA-256', correspondence['prompt_sha256']),
                ('표본 시드', args.sample_seed), ('그룹별 목표 표본 수', args.sample_size),
                ('서로 다른 표본 대사 수', len(sampled)), ('평가 오류 행 수', len(errors)),
                ('연구자 검증 파일', str(args.validation) if args.validation else None),
            ], ((1, 92),))
            table(book, '평가 모델', ('평가자', '모델 버전', '결과 파일'), judge_metadata, ((2, 85),))
            table(book, '평가 오류', ERRORS, errors, ((1, 70), (4, 65)))
            table(book, '연구자 검증', ('항목', '고유 표본 수', '연구자 응답 수', '일치 수', '일치율'),
                  validation).set_column(4, 4, 22, percent)
            table(book, '검증 표본 배정', ('모델 ID', '입력 ID', '일치 대사 후보 수', '선정 수', '평가ID 목록'),
                  allocations, ((4, 70),))
        table(book, '집계 기준', ('항목', '정의'), [
            ('미평가', '둘 중 한 항목이라도 공란이거나 불일치 항목의 최종판정이 공란. LLM 생성 요청만 미평가 수에 포함.'),
            ('R_on-time', '적합한 LLM 대사 중 준비시간이 기준 이하인 요청 수 ÷ 전송한 본 요청 수.'),
            ('준비시간 누락', '분모에 포함하고 R_on-time 분자에서 제외.'),
            ('세 가지 비율', '각 항목의 O 수 또는 두 항목 모두 O인 수 ÷ 전체 전송 수 또는 LLM 생성 수. 항목별 O는 다른 항목이 공란이어도 그 항목 비율에 포함.'),
            ('평가자 일치도', '평가자 쌍별로 두 사람이 모두 응답한 항목만 사용. 정의 불가인 kappa는 공란.'),
            ('X 개수', '모델별 입력 ID와 대사 쌍을 한 번씩 세며, 항목별 확정 X만 포함.'),
            ('최종판정', '불일치 시트의 불일치 항목에 대해서만 대응하는 최종판정 열에 O/X 입력.'),
        ], ((0, 29), (1, 98)))
    print(args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build_parser = commands.add_parser('build')
    merge_parser = commands.add_parser('merge')
    for command in (build_parser, merge_parser):
        command.add_argument('batches', nargs='+', type=pathlib.Path)
    build_parser.add_argument('--output', type=pathlib.Path, default=pathlib.Path('DialogueReview'))
    build_parser.add_argument('--rules', type=pathlib.Path, default=RULES)
    build_parser.add_argument('--shuffle-seed', type=int, default=42071)
    merge_parser.add_argument('--mapping', type=pathlib.Path, required=True)
    inputs = merge_parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--review', type=pathlib.Path, action='append', default=[])
    inputs.add_argument('--judge', nargs=3, metavar=('NAME', 'VERSION', 'CSV'), action='append')
    merge_parser.add_argument('--validation', type=pathlib.Path, help='Completed researcher sample CSV')
    merge_parser.add_argument('--sample-size', type=int, default=5)
    merge_parser.add_argument('--sample-seed', type=int, default=48103)
    merge_parser.add_argument('--adjudication', type=pathlib.Path)
    merge_parser.add_argument('--output', type=pathlib.Path, default=pathlib.Path('대사 평가 결과.xlsx'))
    args = parser.parse_args()
    if args.command == 'merge' and (args.sample_size < 1 or (args.validation and not args.judge)):
        parser.error('Use a positive --sample-size and provide --judge for --validation.')
    try:
        (build if args.command == 'build' else merge)(args)
    except (ValueError, OSError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

