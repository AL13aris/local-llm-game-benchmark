"""Small live progress snapshot. ETA is based on observed throughput, not a promise."""
import json
import statistics
from datetime import datetime,timezone


def seconds(start,end):
    try:return max(0,(datetime.fromisoformat(end.replace('Z','+00:00'))-datetime.fromisoformat(start.replace('Z','+00:00'))).total_seconds())
    except (ValueError,TypeError,AttributeError):return None


def duration(value):
    if value is None:return '계산 중'
    value=int(value)
    if value<3600:return f'{value//60}분 {value%60}초'
    return f'{value//3600}시간 {(value%3600)//60}분'


def snapshot(directory,report):
    plan=report['plan'];per=plan['mainRequestsPerCondition'];prep=plan['warmupRequestsPerCondition']+plan['speedProbeRequestsPerCondition']
    total=per*len(plan['conditions'])*len(report['models'])
    actual=resolved=finished=0;rates=[];overheads=[];current=None
    completed_models=0
    for mi,model in enumerate(report['models']):
        if model.get('status')=='Finished' or (model.get('ended_utc') and model.get('status')!='Cancelled'):completed_models+=1
        elif current is None and model.get('status')=='Preparing' and all(c['status']=='Pending' for c in model['conditions']):
            current=f'모델 {mi+1}/{len(report["models"])} {model["label"]} · 파일 확인·입력 내보내기·모델 로딩'
        for ci,c in enumerate(model['conditions']):
            records=[]
            if c.get('result_directory'):
                try:
                    for line in (directory.__class__(c['result_directory'])/'requests.jsonl').read_text(encoding='utf-8').splitlines():
                        try:records.append(json.loads(line))
                        except ValueError:pass  # Writer may be in the middle of its last line.
                except OSError:pass
            main=[r for r in records if not r.get('is_warmup') and not r.get('is_speed_probe')]
            n=len(main) if records else c.get('sent',0) or 0
            actual+=n
            terminal=bool(c.get('ended_utc')) and c['status'] not in ('Cancelled','PreparingScene','Benchmarking','Loading')
            if terminal:finished+=1;resolved+=per
            else:resolved+=min(n,per)
            if len(records)>2:
                span=seconds(records[0].get('utc_started'),records[-1].get('utc_ended'))
                if span:rates.append(span/len(records))
            span=seconds(c.get('requests_started_utc'),c.get('requests_ended_utc'))
            whole=seconds(c.get('started_utc'),c.get('ended_utc'))
            if span is not None and whole is not None:overheads.append(max(0,whole-span))
            if c.get('started_utc') and not c.get('ended_utc'):
                warm=sum(bool(r.get('is_warmup')) for r in records);probes=sum(bool(r.get('is_speed_probe')) for r in records)
                phase='맵 로딩·안정화' if c['status']=='PreparingScene' else '요청 준비'
                if c['status']=='Benchmarking':phase=f'워밍업 {warm}/{plan["warmupRequestsPerCondition"]} · 판정 {probes}/{plan["speedProbeRequestsPerCondition"]} · 본 요청 {n}/{per}'
                boxes=c.get('boxes',0)
                try:
                    heartbeat=json.loads((directory.__class__(c['directory'])/'load/heartbeat.json').read_text(encoding='utf-8'))
                    boxes=heartbeat.get('boxes',boxes)
                except (OSError,ValueError,KeyError):pass
                current=f'모델 {mi+1}/{len(report["models"])} {model["label"]} · 조건 {ci+1}/{len(plan["conditions"])} {c["label"]}\n{phase}'
                if c.get('scene')=='physics_boxes':current+=f' · 실제 상자 {boxes:,}개'
    elapsed=seconds(report.get('started_utc'),datetime.now(timezone.utc).isoformat()) or 0
    remaining_conditions=max(0,len(report['models'])*len(plan['conditions'])-finished)
    eta=None
    if rates:
        rate=statistics.median(rates[-8:])
        overhead=statistics.median(overheads) if overheads else 25  # Startup allowance until observed.
        eta=max(0,(total-resolved+remaining_conditions*prep)*rate+remaining_conditions*overhead)
    if report['status']=='CalibratingWithoutLLM':
        eta=None;current='LLM 없는 사전 부하 보정'
        try:
            h=json.loads((directory/'calibration_physics/load/heartbeat.json').read_text(encoding='utf-8'))
            current+=f' · 실제 상자 {h["boxes"]:,}개'
            if (directory/'calibration_physics/load/READY').exists():
                done=json.loads((directory/'landscape_preflight.json').read_text(encoding='utf-8')) if (directory/'landscape_preflight.json').exists() else []
                current=f'LLM 없는 맵·옵션 사전 검사 · 완료 {len(done)}/10'
        except (OSError,ValueError,KeyError):pass
    if report['status'] not in ('Running','CalibratingWithoutLLM'):eta=None
    text=(current or f'모델 준비 또는 결과 저장 · 모델 완료 {completed_models}/{len(report["models"])}')
    percent=100*resolved/total if total else 0
    text+=f'\n진행 {percent:.1f}% · 본 요청 기록 {actual:,}/{total:,} · 조건 완료 {finished}/{len(plan["conditions"])*len(report["models"])} · 경과 {duration(elapsed)} · 남은 예상 {duration(eta)}'
    text+='\n예상 시간은 현재 관측 속도 기준이며 모델·부하·제외 조건에 따라 달라집니다.'
    return dict(percent=round(percent,1),actual_main=actual,planned_main=total,
                completed_conditions=finished,elapsed_seconds=elapsed,estimated_remaining_seconds=eta,display_text=text)


def save(directory,report):
    try:
        data=snapshot(directory,report)
        report['progress']=data
        temporary=directory/'progress.tmp.json'
        temporary.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        from atomic_files import replace_with_retry
        replace_with_retry(temporary, directory/'progress.json')
    except (OSError,ValueError,KeyError):pass  # A UI reader must never abort measurement.
