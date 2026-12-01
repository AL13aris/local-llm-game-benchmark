"""Assemble saved experiment observations for Excel export."""
import json
import math
import pathlib
import statistics
from datetime import datetime
from matrix_plan import render_settings
from collect_system_info import workbook_rows


def find_spreadsheet_runtime(root):
    from xlsx_report import library
    return dict(engine='XlsxWriter', version=library().__version__)


def rows(path):
    if not path.is_file(): return []
    result = []
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if line.strip(): result.append(json.loads(line))
    return result


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def average(values):
    valid = [n for v in values if (n := number(v)) is not None]
    return statistics.mean(valid) if valid else None


def maximum(values):
    valid = [n for v in values if (n := number(v)) is not None]
    return max(valid) if valid else None


def stamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() if value else None


HEADERS = ['모델', '조건', '조건 내 번호', '입력 ID', '상태', '사유', '요청 전송 (1/0)', 'LLM 성공 (1/0)', 'HTTP 시도 수',
           '첫 시도 유효 TPS', '첫 시도 유효 TTFT (s)', 'LLM 준비시간 (s)', '첫 시도 출력 토큰', '첫 시도 생성시간 (ms)',
           '첫 시도 HTTP', '대사 출처', '생성 대사', 'GPU 사용률 평균 (%)', 'GPU 전체 메모리 최대 (MiB)',
           '서버 RAM 최대 (MiB)', 'UE RAM 최대 (MiB)', '자원 샘플 수', '시작 UTC', '종료 UTC', '요청 ID',
           '원자료 폴더', '배치 ID', '샘플 구간 UE FPS', '깨어 있는 물리 상자 평균']
HEADERS[2:2] = ['맵', '그래픽 옵션']
HEADERS += ['품질 단계 (0~3)', '렌더 비율 (%)', 'FPS 제한 (0=해제)', '출력 너비', '출력 높이']
HEADERS += ['맵 준비 완료 UTC', '맵 로딩 및 안정화 (s)']
HEADERS += ['PC ID', '요청 시드']


def build_data(report, model):
    count = report['plan']['mainRequestsPerCondition']
    data = dict(model=model['label'], model_id=model['id'], batch_id=report['batch_id'],
                development=report['development_run'], fixture=report['test_fixture'], headers=HEADERS,
                main=[], preparation=[], attempts=[], conditions=[], metadata=[])
    data['pc_id']=(report.get('system_info') or {}).get('pc_id')
    data['system_info_rows']=workbook_rows(report.get('system_info'),report.get('runtime_version'))
    source = pathlib.Path(model.get('export_directory', ''))
    tasks = json.loads((source / 'cases.json').read_text(encoding='utf-8'))['tasks'] if (source / 'cases.json').is_file() else []
    main_tasks = [(i, t) for i, t in enumerate(tasks) if not t.get('is_warmup') and not t.get('is_speed_probe')]
    for condition in model['conditions']:
        graphics = render_settings(report['plan'], condition)
        map_label, option_label = condition['mapLabel'], condition['optionLabel']
        folder = pathlib.Path(condition.get('directory', model['directory'] + '/' + condition['id']))
        output = folder / 'requests'
        requests, attempts = rows(output / 'requests.jsonl'), rows(output / 'attempts.jsonl')
        resources, frames = rows(folder / 'resources.jsonl'), rows(folder / 'load/frames.jsonl')
        requested = {r['planned_task_index']: r for r in requests}
        skipped = {r['planned_task_index']: r for r in rows(output / 'skipped_requests.jsonl')}
        attempts_by_id = {}
        for a in attempts:
            attempts_by_id.setdefault(a['request_id'], []).append(a)
            data['attempts'].append([model['id'], condition['id'], map_label, option_label, a['request_id'], a['attempt_index'], a.get('http_status'),
                a.get('protocol_valid'), a.get('error'), a.get('tps_server'), a.get('ttft_client_s'), a.get('predicted_tokens'),
                a.get('predicted_ms'), a.get('prompt_tokens'), a.get('cache_tokens'), a.get('finish_reason'), a.get('raw_request'), a.get('raw_response'), a.get('requested_seed')])
        def record(index, task, request, ordinal):
            first = next((a for a in attempts_by_id.get(request.get('request_id'), []) if a['attempt_index'] == 0), {})
            valid = first.get('protocol_valid') is True and request.get('llm_generation_succeeded') is True
            started, ended = number(request.get('t_0')), number(request.get('ended_at'))
            samples = [r for r in resources if started is not None and ended is not None and started <= r['monotonic_s'] <= ended]
            devices = [d for r in samples for d in r.get('gpu_devices') or []]
            def memory(pid):
                return maximum(p.get('working_set_bytes') / 1048576 if number(p.get('working_set_bytes')) is not None else None
                    for r in samples for p in r['processes'] if p['pid'] == pid)
            begin_utc, end_utc = stamp(request.get('utc_started')), stamp(request.get('utc_ended'))
            frame_rows = [f for f in frames if begin_utc is not None and end_utc is not None and begin_utc <= stamp(f['utc']) <= end_utc and f['ready']]
            frame_s = sum(f['frame_time_sum_s'] for f in frame_rows)
            fps = sum(f['frame_count'] for f in frame_rows) / frame_s if frame_s > 0 else None
            missing = skipped.get(index, {})
            case = task.get('case', {})
            case_id = next((v for k, v in case.items() if k.lower() == 'caseid'), None)
            return [model['id'], condition['id'], map_label, option_label, ordinal, request.get('case_id', case_id), request.get('status', 'NotRun'),
                request.get('error') or missing.get('reason') or (None if request else condition.get('detail') or condition['status']), int(bool(request)),
                int(request.get('llm_generation_succeeded', False)), request.get('attempt_count', 0), first.get('tps_server') if valid else None,
                first.get('ttft_client_s') if valid else None, request.get('ready_s') if request.get('llm_generation_succeeded') else None,
                first.get('predicted_tokens'), first.get('predicted_ms'), first.get('http_status'), request.get('source'), request.get('dialogue'),
                average(d.get('utilization_pct') for d in devices), maximum(d.get('used_mib') for d in devices),
                memory(condition.get('server_pid')), memory(condition.get('engine_pid')), len(samples),
                request.get('utc_started'), request.get('utc_ended'), request.get('request_id'), str(output), report['batch_id'],
                fps, average(f.get('awake_bodies') for f in frame_rows), graphics['qualityLevel'], graphics['screenPercentage'],
                graphics['maxFPS'], report['plan']['width'] if condition['stage'] else None, report['plan']['height'] if condition['stage'] else None,
                condition.get('load_profile',{}).get('ready_utc'), condition.get('load_profile',{}).get('ready_elapsed_seconds'), data['pc_id'], request.get('requested_seed')]
        for ordinal in range(count):
            index, task = main_tasks[ordinal] if ordinal < len(main_tasks) else (ordinal + report['plan']['warmupRequestsPerCondition'] + report['plan']['speedProbeRequestsPerCondition'], {})
            data['main'].append(record(index, task, requested.get(index, {}), ordinal + 1))
        for index, task in enumerate(tasks):
            if task.get('is_warmup') or task.get('is_speed_probe'):
                request = requested.get(index)
                if request:
                    data['preparation'].append(record(index, task, request, index + 1) + ['Warmup' if task.get('is_warmup') else 'SpeedProbe'])
        baseline = next((b.get('ue_only_baseline',{}) for b in report.get('calibration',{}).get('landscapes',[]) if b['id']==condition['id']), {})
        data['conditions'].append(dict(id=condition['id'], label=condition['label'], map=map_label, option=option_label,
            graphics=graphics, baseline=baseline, boxes=condition['boxes'], status=condition['status'],
            detail=condition.get('detail'),landscape_skip=condition.get('landscape_skip'),
            eligibility=(condition.get('eligibility') or {}).get('status', 'NotEvaluated'),
            probe_median=(condition.get('eligibility') or {}).get('median_tps'),
            resource_status=condition.get('resource_collection_status', 'NotStarted')))
    data['metadata'] = [
        ['모델', model['id']], ['배치 ID', report['batch_id']], ['개발 확인 실행', report['development_run']],
        ['가상 서버 검증', report['test_fixture']], ['NullRHI 검증', report['null_rhi']],
        ['모델 파일 SHA-256 (실제 검사)', model.get('model_sha256')],
        ['배포자가 제공한 SHA-256', model.get('expected_model_sha256')],
        ['모델 파일 확인 방식', model.get('model_file_check', '이전 배치 기록')], ['llama.cpp 버전', report['runtime_version']],
        ['공통 요청 코드 SHA-256', report['request_client_sha256']], ['UE 생성 요청 파일 SHA-256', model.get('payload_export_sha256')],
        ['UE 벤치마크 모듈 SHA-256', report.get('ue_module_sha256')],
        ['조건당 본 요청 계획', count], ['모델당 본 요청 계획', count * len(model['conditions'])],
        ['조건당 워밍업', report['plan']['warmupRequestsPerCondition']], ['조건당 속도 판정', report['plan']['speedProbeRequestsPerCondition']],
        ['최소 서버 TPS', report['plan']['minimumServerTPS']], ['부하 정의', report['plan']['loadDefinition']],
        ['요청 사이 고정 휴식 (s)',report['plan'].get('cooldownSeconds',0)],
        ['요청 순서','이전 응답 완료와 서버 유휴 상태 확인 후 다음 요청 전송'],
        ['미실행 값', 'NotRun 행은 계획 항목이며 실제 측정값이 아님. 속도값은 빈칸으로 유지.'],
        ['TPS / TTFT 통계', '첫 HTTP 시도가 형식 검증을 통과한 요청만 집계. 재시도는 HTTP 시도 시트에 보존.'],
        ['GPU 메모리 범위', 'nvidia-smi GPU 장치 전체 사용량. 프로세스별 VRAM이 아님.'],
        ['프레임 지표', 'UE Actor Tick 간격 기반 샘플 FPS. GPU 렌더 시간·물리적 화면 표시 시간과 다름.'],
        ['조건 간 코드', 'UE 공용 C++ 코드가 생성한 같은 payload를 run_condition.py로 모든 조건에 재생. UE는 물리/렌더 부하를 담당.'],
        ['서버 수명', '모델별 1회 로딩, 조건 전환마다 프롬프트 캐시 초기화; 로딩/워밍업/판정은 본측정에서 제외.' if not report['plan']['serverRestartPerCondition'] else '조건마다 서버 재시작 (대조 검증)'],
        ['프롬프트 캐시 검증','슬롯 erase 후 빈 상태 확인; 요청마다 cache_prompt=false와 보고된 cache_tokens=0 확인'],
        ['GPU 적재 기준','런타임 로그의 전체 GPU 레이어 적재 확인 후 요청; 부분 적재/명시적 CUDA 메모리 부족은 미실행'],
        ['모델 GPU 적재 검증',json.dumps(model.get('gpu_offload_verification'),ensure_ascii=False)],
        ['CUDA 메모리 부족 로그',model.get('cuda_memory_failure')],
        ['해상도', f"{report['plan']['width']} x {report['plan']['height']}"], ['프레임 제한', report['plan']['maxFPS']],
        ['상자 생성률 / s', report['plan']['spawnPerSecond']], ['상자 목표 도달 후 준비 대기 / s', report['plan']['settleSeconds']],
        ['랜드스케이프 공통 설정', json.dumps(report['plan'].get('landscape',{}),ensure_ascii=False)],
        ['일반 옵션', 'Low/Medium/High/Epic: 1080p, 렌더 비율 100%, 60 FPS. GPU 90% 기준은 최대 부하에만 적용.'],
        ['UE 단독 보정 상자 수', json.dumps(report.get('calibration',{}).get('stage_counts',[]))],
        ['이전 상자 수 사용', json.dumps(report.get('calibration',{}).get('physics_reused_from'), ensure_ascii=False)],
        ['보정 원자료', str(pathlib.Path(model['directory']).parent/'calibration.json')], ['원자료', model['directory']]]
    data['metadata'] += [['PC ID',data['pc_id']],['PC 정보 원자료',report.get('system_info_file')],
                         ['PC 정보 수집 시각',(report.get('system_info') or {}).get('captured_utc')]]
    for c in report['plan']['conditions'][6:]:
        data['metadata'].append([c['id'],json.dumps(dict(graphics=c['graphics'],landscape=c['landscape'],requireGpuQualification=c['requireGpuQualification']),ensure_ascii=False)])
    for c in report.get('calibration',{}).get('landscapes',[]):
        data['metadata'].append([c['id']+' UE 단독 사전 측정',json.dumps(c.get('ue_only_baseline',{}),ensure_ascii=False)])
    for c in model['conditions']:
        if c.get('landscape_skip'):
            data['metadata'].append([c['id']+' 랜드스케이프 건너뛰기',json.dumps(c['landscape_skip'],ensure_ascii=False)])
        data['metadata'].append([c['id']+' GPU 적재',json.dumps(c.get('gpu_offload_verification'),ensure_ascii=False)])
        data['metadata'].append([c['id']+' 서버·캐시',json.dumps({k:c.get(k) for k in ['server_pid','server_lifetime','cache_reset','request_cache_verified','server_retained_after_condition']},ensure_ascii=False)])
        if c.get('load_profile'):
            data['metadata'].append([c['id']+' 실제 적용', json.dumps(c['load_profile'].get('graphics',{}),ensure_ascii=False)])
            data['metadata'].append([c['id']+' 로딩 완료', json.dumps(c['load_profile'].get('loading_readiness',{}),ensure_ascii=False)])
    assert len(data['main']) == count * len(model['conditions'])
    return data


def export_model(root, report, model, runtime, preview=False):
    from xlsx_report import write_model
    output = pathlib.Path(model['directory']) / 'results.xlsx'
    write_model(output, build_data(report, model))
    return output


def export_comparison(root, report, directory, runtime, preview=False):
    from export_only import assemble_comparison
    from xlsx_report import write_comparison
    entries = []
    for model in report['models']:
        if not model.get('directory'):
            continue
        entries.append((report, model, build_data(report, model), model.get('workbook')))
    groups, batches = assemble_comparison(entries)
    output = directory / '전체 모델 비교.xlsx'
    write_comparison(output, groups, batches)
    return output
