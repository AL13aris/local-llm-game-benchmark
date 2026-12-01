"""Write Excel workbooks from saved measurement data using the bundled XlsxWriter."""
import pathlib
import statistics
import sys
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from atomic_files import replace_with_retry

VENDOR = pathlib.Path(__file__).resolve().parent / 'ExcelVendor'
METRICS = ('TPS 중앙값', 'TTFT 평균 (초)', '대사 준비시간 평균 (초)',
           'UE FPS 평균', 'GPU 사용률 평균 (%)', 'GPU 메모리 최대 (GiB)')
COLORS = ('#0072B2', '#E69F00', '#009E73', '#CC79A7', '#D55E00', '#56B4E9',
          '#8B4513', '#6A3D9A', '#1B7837', '#B2182B', '#666666', '#A6761D')


def library():
    if not (VENDOR / 'xlsxwriter/__init__.py').is_file():
        raise RuntimeError('Excel library missing: Tools/ExcelVendor/xlsxwriter')
    sys.path.insert(0, str(VENDOR))
    try:
        import xlsxwriter
    finally:
        sys.path.pop(0)
    return xlsxwriter


@contextmanager
def workbook(output):
    temporary = output.with_name(f'{output.stem}.{uuid.uuid4().hex[:8]}.tmp.xlsx')
    try:
        with library().Workbook(str(temporary), {
            'strings_to_formulas': False, 'strings_to_urls': False,
            'tmpdir': str(output.parent)
        }) as book:
            yield book
        replace_with_retry(temporary, output)
    finally:
        if temporary.is_file():
            temporary.unlink()


def table(book, name, headers, rows, wide=()):
    sheet = book.add_worksheet(name)
    title = book.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#26374B', 'text_wrap': True})
    sheet.hide_gridlines(2)
    sheet.freeze_panes(1, 0)
    sheet.set_column(0, len(headers)-1, 21)
    for column, width in wide:
        sheet.set_column(column, column, width)
    sheet.set_row(0, 32)
    sheet.write_row(0, 0, headers, title)
    for index, row in enumerate(rows, 1):
        sheet.write_row(index, 0, row)
    if rows:
        sheet.autofilter(0, 0, len(rows), len(headers)-1)
    return sheet


def summarize(data):
    index = {name: i for i, name in enumerate(data['headers'])}
    by_condition = {c['id']: [] for c in data['conditions']}
    for row in data['main']:
        by_condition[row[index['조건']]].append(row)

    def numbers(rows, name):
        return [row[index[name]] for row in rows if type(row[index[name]]) in (int, float)]

    def statistic(rows, name, function):
        values = numbers(rows, name)
        return function(values) if values else None

    result = []
    for condition in data['conditions']:
        rows = by_condition[condition['id']]
        count = len(rows)
        sent = sum(numbers(rows, '요청 전송 (1/0)'))
        success = sum(numbers(rows, 'LLM 성공 (1/0)'))
        tps = numbers(rows, '첫 시도 유효 TPS')
        memory = statistic(rows, 'GPU 전체 메모리 최대 (MiB)', max)
        median = statistics.median(tps) if tps else None
        ttft = statistic(rows, '첫 시도 유효 TTFT (s)', statistics.mean)
        ready = statistic(rows, 'LLM 준비시간 (s)', statistics.mean)
        fps = statistic(rows, '샘플 구간 UE FPS', statistics.mean)
        utilization = statistic(rows, 'GPU 사용률 평균 (%)', statistics.mean)
        baseline = condition['baseline']
        graphics = condition['graphics']
        summary = [condition['id'], condition['map'], condition['option'], condition['status'],
                   count, sent, success, count-sent, len(tps), statistics.mean(tps) if tps else None,
                   median, ttft, ready, fps, utilization, memory, baseline.get('fps'),
                   max(baseline.get('gpu_median_by_uuid', {}).values(), default=None),
                   baseline.get('gpu_memory_peak_mib'), graphics['screenPercentage'], graphics['maxFPS'],
                   graphics['qualityLevel'], condition['boxes'], condition['eligibility'], condition['resource_status'],
                   condition.get('detail')]
        metrics = [median, ttft, ready, fps, utilization, memory / 1024 if memory is not None else None]
        result.append((summary, metrics))
    return result


def add_charts(book, sheet, conditions, series, bar_charts=False):
    sheet.hide_gridlines(2)
    chart_types = ['column', 'line'] if bar_charts else ['line']
    for metric, title in enumerate(METRICS):
        first = 2 + metric * (len(conditions) + 3)
        sheet.write(first, 18, '조건')
        for index, condition in enumerate(conditions):
            short = condition.replace('L_TOWER_', 'T-').replace('L_CASTLE_', 'C-')
            sheet.write(first + index + 1, 18, short)
        for column, (name, values) in enumerate(series, 19):
            sheet.write(first, column, name)
            for index, row in enumerate(values):
                if row[metric] is not None:
                    sheet.write_number(first + index + 1, column, row[metric])
        for index, kind in enumerate(chart_types):
            chart = book.add_chart({'type': kind})
            chart.set_title({'name': title})
            chart.set_x_axis({'label_position': 'low'})
            chart.set_y_axis({'num_format': '0.00'})
            chart.set_legend({'position': 'top'} if len(series) > 1 else {'none': True})
            chart.set_size({'width': 1050, 'height': 420})
            chart.show_blanks_as('gap')
            for offset, (name, _) in enumerate(series):
                column = 19 + offset
                color = COLORS[offset % len(COLORS)]
                appearance = {'line': {'color': color, 'width': 2}} if kind == 'line' else {'fill': {'color': color}}
                chart.add_series(dict(name=name, categories=[sheet.name, first+1, 18, first+len(conditions), 18],
                    values=[sheet.name, first+1, column, first+len(conditions), column], **appearance))
            sheet.insert_chart(3 + (metric * len(chart_types) + index) * 23, 0, chart)


def write_unique_dialogues(book, data):
    sent, generated, unique = Counter(), Counter(), Counter()
    dialogues = defaultdict(list)
    for values in data['main']:
        row = dict(zip(data['headers'], values))
        input_id = row['입력 ID']
        if input_id is None:
            continue
        sent[input_id] += int(bool(row['요청 전송 (1/0)']))
        if not row['요청 전송 (1/0)']:
            continue
        if row['대사 출처'] not in {'LLMFirstAttempt', 'LLMAfterRetry'}:
            continue
        generated[input_id] += 1
        dialogue = (row['생성 대사'] or '').strip()
        if dialogue:
            dialogues[input_id, dialogue].append((row['조건'], row['요청 시드']))
    for input_id, _ in dialogues:
        unique[input_id] += 1
    totals = [(input_id, sent[input_id], generated[input_id], unique[input_id]) for input_id in sorted(sent)]
    sheet = table(book, '고유 대사', ['입력 ID', '본 요청 수 (전송)', 'LLM 생성 수', '고유 대사 수'],
                  [], ((1, 74),))
    for index, total in enumerate(totals, 1):
        sheet.write_row(index, 0, total)
    start = len(totals) + 2
    header = book.add_format({'bold': True, 'bg_color': '#26374B', 'font_color': '#FFFFFF'})
    sheet.write_row(start, 0, ['입력 ID', '대사', '등장 횟수', '등장한 조건 목록', '해당 시드 목록'], header)
    sheet.set_column(3, 4, 44)
    for index, ((input_id, dialogue), requests) in enumerate(sorted(dialogues.items()), start + 1):
        conditions = ', '.join(sorted({condition for condition, _ in requests}))
        seeds = ', '.join(str(seed) for seed in sorted({seed for _, seed in requests if seed is not None}))
        sheet.write_row(index, 0, (input_id, dialogue, len(requests), conditions, seeds))
    if dialogues:
        sheet.autofilter(start, 0, start + len(dialogues), 4)



def write_model(output, data):
    rows = summarize(data)
    summary_headers = ['조건 ID', '맵', '그래픽 옵션', '진행 상태', '계획', '실행', 'LLM 성공', '미실행',
                       '유효 TPS 수', '평균 TPS', '중앙 TPS', '평균 TTFT (s)', '평균 준비시간 (s)',
                       '평균 샘플 FPS', 'GPU 평균 (%)', 'GPU 최대 (MiB)', 'UE 단독 FPS',
                       'UE 단독 GPU 중앙값 (%)', 'UE 단독 GPU 최대 (MiB)', '렌더 비율 (%)',
                       'FPS 제한 (0=해제)', '품질 단계 (0~3)', '물리 상자', '속도 판정', '자원 수집', '사유']
    attempts_headers = ['모델', '조건', '맵', '그래픽 옵션', '요청 ID', '시도 번호', 'HTTP', '형식 검증 통과',
                        '오류', '서버 TPS', 'TTFT (s)', '출력 토큰', '생성시간 (ms)', '입력 토큰',
                        '캐시 토큰', '종료 사유', '원본 요청 파일', '원본 응답 파일', '요청 시드']
    with workbook(output) as book:
        table(book, '조건 요약', summary_headers, [row[0] for row in rows], ((0, 26), (3, 31), (25, 65)))
        charts = book.add_worksheet('그래프')
        charts.write(0, 0, f"{data['model']} · {data['batch_id']}")
        charts.write(1, 0, '검증용 가상 지표' if data['fixture'] else '개발 확인 실행' if data['development'] else '본측정')
        add_charts(book, charts, [c['id'] for c in data['conditions']],
                   [(data['model'], [row[1] for row in rows])], bar_charts=True)
        table(book, '본 요청', data['headers'], data['main'], ((0, 30), (7, 45), (18, 60)))
        table(book, '워밍업 및 판정', data['headers']+['준비 단계'], data['preparation'])
        table(book, 'HTTP 시도', attempts_headers, data['attempts'], ((16, 52), (17, 52)))
        table(book, '실행 조건', ['항목', '값'], data['metadata'], ((0, 35), (1, 105)))
        table(book, 'PC 정보', ['구분', '항목', '값', '단위', '출처 및 설명'], data['system_info_rows'],
              ((1, 34), (2, 62), (4, 55)))
        write_unique_dialogues(book, data)
    return [row[1] for row in rows]


def write_comparison(output, groups, batches, *, catalog=None):
    summary, sources, computers = [], [], []
    for group in groups:
        for model in group['models']:
            for condition, metrics, status in zip(group['conditions'], model['metrics'], model['statuses']):
                summary.append([group['number'], model['label'], model['batch_id'], model['pc_id'],
                                condition, *metrics, status, model['file']])
    for batch in batches:
        sources.append([batch['batch_id'], batch['pc_id'], batch['status'], batch['started_utc'],
                        batch['ended_utc'], batch['directory'], ', '.join(map(str, batch['stage_counts'])),
                        batch['minimum_tps'], batch['fixture'], batch['development']])
        computers.extend([batch['batch_id'], *row] for row in batch['pc_rows'])
    with workbook(output) as book:
        table(book, '모델 비교', ['비교 그룹', '모델', '배치 ID', 'PC ID', '조건', *METRICS, '상태', '모델별 결과 파일'],
              summary, ((1, 38), (2, 37), (12, 78)))
        for group in groups:
            name = '그래프' if len(groups) == 1 else f"그래프 {group['number']}"
            sheet = book.add_worksheet(name)
            sheet.write(0, 0, f"비교 그룹 {group['number']} · PC {group['models'][0]['pc_id'] or '미확인'}")
            sheet.write(1, 0, '실행 조건·PC·상자 수·요청 입력이 같은 계열을 한 그래프에 표시합니다.')
            if group['settings']['fixture'] or group['settings']['development']:
                sheet.write(2, 0, '가상 검사 데이터' if group['settings']['fixture'] else '개발 확인 실행')
            add_charts(book, sheet, group['conditions'], [(model['series'], model['metrics']) for model in group['models']])
        table(book, '실행 배치', ['배치 ID', 'PC ID', '상태', '시작 UTC', '종료 UTC', '원자료 폴더',
                                '상자 1~5단계', '최소 TPS', '가상 검증', '개발 실행'], sources,
              ((0, 38), (5, 85)))
        table(book, 'PC 정보', ['배치 ID', '구분', '항목', '값', '단위', '출처 및 설명'], computers,
              ((0, 38), (2, 34), (3, 62), (5, 55)))
        keys = dict(pc='PC·드라이버·전원·OS', plan='실험 계획', runtime='서버 버전',
                    runtime_files='서버 파일', request_client='요청 코드', ue='UE 빌드',
                    stage_counts='상자 수', fixture='가상 검사 여부', development='개발 실행 여부',
                    null_rhi='렌더링 여부', payload='요청 내용', unconfirmed_batch='기록 부족')
        reference = groups[0]['settings'] if groups else {}
        group_rows = []
        for group in groups:
            settings = group['settings']
            differences = [label for key, label in keys.items() if settings.get(key) != reference.get(key)]
            group_rows.append([group['number'], len(group['models']), ', '.join(differences) or '기준 그룹',
                               group['key']])
        table(book, '비교 기준', ['그룹', '모델 기록 수', '그룹 1과 다른 항목', '조건 식별값'], group_rows,
              ((2, 62), (3, 70)))
        if catalog is not None:
            headers, rows = catalog
            table(book, '측정 목록', headers, rows, ((2, 40), (7, 55), (8, 90), (9, 90)))
