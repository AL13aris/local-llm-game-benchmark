"""PC-aware publication and charts. No measurement or raw-data writes."""
import copy
import json
import time
from collections import defaultdict
from batch_results import comparison_key
from result_layout import save_json, copy_file, stamp, write_bytes
from dialogue_judge_csv import write_csv
from team_results import load, selected_reports
from xlsx_report import table


def state_status(root, status, detail=''):
    (root/'Saved/ResultsPostprocess').mkdir(parents=True,exist_ok=True)
    (root/'결과').mkdir(parents=True,exist_ok=True)
    save_json(root/'Saved/ResultsPostprocess/team-status.json', dict(status=status, detail=detail, updated=stamp()))
    write_bytes(root/'결과/합산 상태.txt', (status+'\r\n'+detail+'\r\n').encode('utf-8-sig'))


def wait_for_measurement(root):
    from postprocess_results import matrix_alive
    announced = False
    while matrix_alive():
        if not announced:
            state_status(root, '대기', '측정 종료 후 자동으로 합산합니다. 이 창을 유지하세요.')
            print('측정 종료 대기 중. 측정 프로세스를 변경하지 않습니다.', flush=True)
            announced = True
        time.sleep(5)


def publish_measurements(root, paths, reports, force=False):
    from postprocess_results import cache_model, safe_name, CATALOG
    from export_only import assemble_comparison
    from xlsx_report import write_comparison
    state = root/'Saved/ResultsPostprocess'
    index = state/'team-published.json'
    previous = load(index) if index.exists() else {}
    active, entries, catalog = {}, [], []
    for directory, report in reports:
        meta = report['_team']
        for model in report['models']:
            key = comparison_key(model['_team_key'])
            count = sum(c['status'] in {'Completed','CompletedWithFailures'} for c in model['conditions'])
            representative = model['_team_selected']
            target = ''
            if representative:
                book, metrics, signature = cache_model(state,report,model,force)
                # A configuration suffix prevents two compatible-PC/different-setting files overwriting each other.
                name = safe_name(meta['alias']+'_'+meta['pc_id'])+'/'+safe_name(model['label'])+'_'+key[:8]+'.xlsx'
                target = paths['measure']/name
                target.parent.mkdir(parents=True,exist_ok=True)
                record = dict(name=name,batch=report['batch_id'],signature=signature)
                if previous.get(key) != record or not target.exists():
                    if target.exists(): copy_file(target, paths['measure']/'이전'/f'{stamp()}_{key[:8]}.xlsx')
                    copy_file(book,target)
                active[key] = record
                entries.append((report,model,metrics,target))
            catalog.append((model['label'],model['id'],report['batch_id'],count,
                            f'{count}/{len(model["conditions"])}','대표' if representative else '', '',
                            '완료 조건 수 우선, 동률이면 최근 배치' if representative else '이전 또는 완료 조건 수가 적은 배치',
                            str(directory),str(target),meta['pc_id'],meta['alias'],key))
    for key, old in previous.items():
        if key not in active and (paths['measure']/old['name']).exists():
            copy_file(paths['measure']/old['name'], paths['measure']/'이전'/f'{stamp()}_{key[:8]}.xlsx')
    headers = (*CATALOG,'PC ID','PC 별칭','설정 그룹')
    groups,batches = assemble_comparison(entries,precomputed=True)
    write_comparison(paths['measure']/'전체 모델 비교.xlsx',groups,batches,catalog=(headers,catalog))
    write_csv(paths['measure']/'측정 목록.csv',headers,catalog)
    save_json(index,active)


def pc_rows(groups):
    seen = set()
    for item in groups.values():
        r = item['report']; meta = r['_team']; info = r.get('system_info') or {}
        if (meta['pc_id'],r['batch_id']) in seen: continue
        seen.add((meta['pc_id'],r['batch_id']))
        win = info.get('windows') or {}
        ram = (win.get('computer') or {}).get('TotalPhysicalMemory')
        cpu = ', '.join(str(c.get('Name','미수집')) for c in win.get('cpus') or []) or '미수집'
        gpus = list(info.get('nvidia_gpus') or [])
        names={g.get('name','').strip().casefold() for g in gpus}
        for adapter in win.get('display_adapters') or []:
            name=adapter.get('Name','')
            if name.strip().casefold() not in names:
                gpus.append(dict(name=name or '미수집',driver_version=adapter.get('DriverVersion','미수집')))
                names.add(name.strip().casefold())
        gpus=gpus or [{}]
        for gpu in gpus:
            yield (meta['pc_id'],meta['alias'],cpu,ram/1024**3 if isinstance(ram,(int,float)) else '미수집',
                   gpu.get('name','미수집'),gpu.get('memory_total_mib','미수집'),gpu.get('driver_version','미수집'),
                   json.dumps(win.get('os','미수집'),ensure_ascii=False),
                   json.dumps(win.get('power_plans','미수집'),ensure_ascii=False),r.get('started_utc','미수집'),
                   r.get('ended_utc','미수집'),r['batch_id'],r.get('runtime_version','미수집'),
                   r.get('ue_module_sha256','미수집'),r.get('request_client_sha256','미수집'),meta['check'])


def cross_group(settings):
    value = copy.deepcopy(settings)
    value.pop('pc',None); value.pop('stage_counts',None)
    for c in value['plan'].get('conditions',[]):
        if c.get('scene') == 'physics_boxes': c.pop('boxes',None)
    return comparison_key(value)[:12]


def extra_sheets(book, root, groups, conditions, summary, by_group):
    provenance=root/'Saved/ResultsPostprocess/team-review-provenance.json'
    table(book,'팀원 평가 출처',('평가자','현재 평가ID','팀원 평가ID','출처','평가 모델','평가 날짜','지시문 해시'),
          load(provenance) if provenance.exists() else [])
    table(book,'PC 사양',('PC ID','PC 별칭','CPU','RAM (GiB)','GPU','VRAM (MiB)','GPU 드라이버','OS',
                         '전원 설정','측정 시작','측정 종료','배치 ID','런타임','UE 해시','측정 클라이언트 해시','확인 상태'),list(pc_rows(groups)))
    audit_path = root/'Saved/ResultsPostprocess/team-import.json'
    audits = load(audit_path) if audit_path.exists() else []
    fields = ('batch','path','alias','pc_id','status','result','reason')
    table(book,'자료 가져오기',('배치 ID','출처 경로','PC 별칭','PC ID','측정 상태','포함 여부','사유'),
          [tuple(a.get(k,'') for k in fields) for a in audits])
    def label(key):
        item=groups[key]; r=item['report']; meta=r['_team']
        gpu=', '.join(g.get('name','미수집') for g in (r.get('system_info') or {}).get('nvidia_gpus') or []) or 'GPU 미수집'
        return f"{meta['alias']} / {meta['pc_id']} / {gpu} / {item['model']['label']} / {key[0][:6]}"
    data=[]
    for row in conditions:
        key=tuple(row[:3]); item=groups[key]
        requests=by_group[key,row[3]]
        sent=[r for r in requests if r['전송']]
        count=lambda state: sum(r['판정']==state for r in sent)
        failed=sum(r['판정']=='평가대상 아님' for r in sent)
        data.append((label(key)+' / '+row[3], label(key), row[3],row[12],row[15],row[7],row[8],row[5],row[9],row[11],
                     count('적합'),count('부적합')+failed,count('미평가'),row[4],.9,5,10,55,
                     cross_group(item['model']['_team_settings']),row[22],row[23],row[20],failed,
                     sum(not r['전송'] for r in requests),row[6],
                     row[3].replace('L_TOWER_','T_').replace('L_CASTLE_','C_')))
    headers=('PC·GPU·모델·조건','PC·GPU·모델','조건','의미 적합률','R_on-time 5초','T_ready 중앙값 (초)',
             'T_ready p95 (초)','TPS 중앙값','평균 FPS','GPU 메모리 최대 (MiB)','적합 요청','부적합·실패 요청',
             '미평가 요청','전송 요청','90% 기준','5초 기준','10초 기준','55 FPS 기준','PC 간 비교 그룹',
             '평가 상태','실제 상자 수','최종 적용 수준','실패·폴백 요청','미실행 요청','TTFT 평균 (초)','꺾은선 조건 표시')
    sheet=table(book,'그래프 데이터',headers,data,((0,90),(1,80)))
    percent=book.add_format({'num_format':'0.0%'})
    sheet.set_column(3,4,20,percent)
    # Charts reference numeric cells written from the exact same condition records as the results table.
    dashboard=book.add_worksheet('그래프')
    dashboard.set_column(0,15,12)
    dashboard.write(0,0,'잠정 결과 포함 · 미평가/부분 측정은 최종 적용 판정 보류. 비율 분모는 전송 요청 전체.')
    dashboard.write(1,0,'PC별 상대 부하 단계 비교: U1~U5 실제 상자 수는 그래프 데이터/모델×조건 결과에서 확인.')
    dashboard.write(2,0,'PC 간 비교 그룹이 같은 행끼리만 비교. 표본 수: 그래프 데이터 전송 요청 열. E0·U5·STRESS 프레임 판정 제외.')
    trends=book.add_worksheet('꺾은선 그래프')
    trends.set_column(0,15,12)
    trends.write(0,0,'기존 막대그래프와 같은 본측정 데이터 · 점은 측정값 · 빈 구간은 미측정/실패/건너뜀이며 0이 아닙니다.')
    trends.write(1,0,'E0만 측정된 모델은 점 하나로 표시됩니다. 사전 속도 검사 TPS는 본측정 TPS에 섞지 않습니다.')
    trends.write(2,0,'T=Tower · C=Castle · U1~U5는 PC별 상대 부하입니다. 서로 다른 장면을 잇는 전체 가로축이 부하 증가 순서는 아닙니다.')
    by_model=defaultdict(list)
    for i,row in enumerate(data,1): by_model[row[1]].append(i)
    pos=4
    specs=[('의미 적합률·R5 (잠정 포함)',[3,4],14,'%'),('적합·부적합·미평가 요청 수',[10,11,12],None,'건'),
           ('T_ready 중앙값·p95',[5,6],[15,16],'초'),('TPS 중앙값',[7],None,'token/s'),
           ('생성 중 평균 FPS',[8],17,'FPS'),('GPU 장치 전체 메모리 최대 (모델 전용 아님)',[9],None,'MiB')]
    def chart_at(title, cols, first,last,category=2,threshold=None,unit='',stack=False,kind='column'):
        chart=book.add_chart({'type':kind,**({'subtype':'stacked'} if stack and kind=='column' else {})})
        for col in cols:
            chart.add_series({'name':['그래프 데이터',0,col], 'categories':['그래프 데이터',first,category,last,category],
                              'values':['그래프 데이터',first,col,last,col],
                              **({'marker':{'type':'circle','size':5},'line':{'width':2},'smooth':False} if kind=='line' else {})})
        if threshold is not None:
            line=book.add_chart({'type':'line'})
            for col in threshold if isinstance(threshold,list) else [threshold]:
                line.add_series({'name':['그래프 데이터',0,col], 'categories':['그래프 데이터',first,category,last,category],
                                 'values':['그래프 데이터',first,col,last,col],'line':{'dash_type':'dash'}})
            chart.combine(line)
        chart.set_title({'name':title}); chart.set_y_axis({'name':unit,**({'num_format':'0%','max':1} if unit=='%' else {})})
        chart.set_size({'width':1000,'height':370}); chart.show_blanks_as('gap')
        if kind=='line':
            chart.set_title({'name':title,'name_font':{'size':12}})
            chart.set_x_axis({'num_font':{'size':9,'rotation':-40}})
            chart.set_legend({'position':'bottom','font':{'size':10}})
            chart.set_size({'width':1100,'height':420})
        return chart
    trend_pos=4
    for name,indices in by_model.items():
        for title,cols,threshold,unit in specs:
            dashboard.insert_chart(pos,0,chart_at(name+' — '+title,cols,min(indices),max(indices),
                                                  threshold=threshold,unit=unit,stack=len(cols)==3))
            pos+=20
            trends.insert_chart(trend_pos,0,chart_at(name+' — '+title,cols,min(indices),max(indices),
                                                    category=25,threshold=threshold,unit=unit,kind='line'))
            trend_pos+=23
    comparison_lines(book, groups, by_model, data, label)
    # Cross-PC charts use separate rows, never summed values or weighted medians.
    comparison=defaultdict(list)
    for row in data: comparison[(row[18],row[2])].append(row)
    for (group,cid),rows in comparison.items():
        if len({row[1].split(' / ')[1] for row in rows})<2: continue
        first=len(data)+1
        for row in rows:
            sheet.write_row(len(data)+1,0,row); data.append(row)
        dashboard.insert_chart(pos,0,chart_at(f'PC 간 비교 {group} / {cid} / 상대 부하 — T_ready',
                                               [5,6],first,len(data),category=1,threshold=[15,16],unit='초'))
        pos+=20
        for title,col,unit,threshold in ([('E0 TPS',7,'token/s',None),('E0 TTFT 평균',24,'초',None)] if cid=='E0'
                                         else [('같은 조건 FPS',8,'FPS',17)]):
            dashboard.insert_chart(pos,0,chart_at(f'{group} / {cid} / {title}',[col],first,len(data),
                                                  category=1,unit=unit,threshold=threshold))
            pos+=20
    pos=model_panels(book,dashboard,groups,summary,by_group,label,pos)
    cids=list(dict.fromkeys(row[3] for row in conditions))
    heat_rows=[]
    for key,item in sorted(groups.items()):
        values={row[3]:row[15] for row in conditions if tuple(row[:3])==key}
        heat_rows.append((label(key),*[values.get(cid) for cid in cids]))
    heat=table(book,'R5 히트맵 (잠정 포함)',('PC·GPU·모델',*cids),heat_rows,((0,95),))
    if heat_rows and cids:
        heat.set_column(1,len(cids),15,percent)
        heat.conditional_format(1,1,len(heat_rows),len(cids),{'type':'3_color_scale','min_type':'num','min_value':0,
                                'mid_type':'num','mid_value':.9,'max_type':'num','max_value':1})


def model_comparison_group(settings):
    """Only model identity may differ; retain prompts, seeds and runtime options."""
    value=copy.deepcopy(settings)
    value.pop('model_artifact',None)
    generation=value.get('generation_settings',{})
    for key in list(generation):
        if key.lower()=='modelid': generation.pop(key)
    args=iter(generation.get('server_arguments',[]))
    normalized=[]
    for arg in args:
        if arg=='--alias': next(args,None)
        else: normalized.append(arg)
    generation['server_arguments']=normalized
    return cross_group(value)


def comparison_lines(book, groups, by_model, data, label):
    """Overlay compatible PCs/models across conditions without changing or filling data."""
    sheet=book.add_worksheet('꺾은선 비교')
    sheet.set_column(0,17,12)
    sheet.write(0,0,'같은 모델의 PC 간 차이와 같은 PC의 모델 간 차이 · 기존 그래프 데이터의 본측정값을 그대로 참조합니다.')
    sheet.write(1,0,'점은 측정값이며 빈 구간은 0이 아닙니다. 미측정 구간을 이어 그리지 않으며 단일 측정값도 점으로 표시합니다.')
    sheet.write(2,0,'동일 비교 그룹만 표시합니다. T=Tower · C=Castle · U1~U5 실제 상자 수는 PC마다 다르며 장면 간 부하 순서는 아닙니다.')
    by_model_group=defaultdict(list)
    by_pc_group=defaultdict(list)
    for key,item in groups.items():
        name=label(key)
        if name not in by_model: continue
        meta=item['report']['_team']
        compatible=cross_group(item['model']['_team_settings'])
        rows=by_model[name]
        categories=tuple(data[i-1][2] for i in rows)
        # Do not overlay unequal plans or incompatible configurations.
        by_model_group[(compatible,item['model']['id'],categories)].append(
            (meta['alias']+' / '+meta['pc_id'],rows,item['model']['label']))
        model_group=model_comparison_group(item['model']['_team_settings'])
        by_pc_group[(model_group,meta['pc_id'],categories)].append(
            (item['model']['label']+' / '+key[0][:6],rows,meta['alias']+' / '+meta['pc_id']))
    colors=['#0072B2','#D55E00','#009E73','#CC79A7','#E69F00','#56B4E9',
            '#332288','#882255','#44AA99','#AA4499','#999933','#666666']
    markers=['circle','square','diamond','triangle']
    metrics=[('TPS 중앙값',7,'token/s'),('TTFT 평균',24,'초'),
             ('T_ready 중앙값',5,'초'),('생성 중 평균 FPS',8,'FPS')]
    position=4
    for mode,blocks in [('같은 모델 · PC 비교',by_model_group),('같은 PC · 모델 비교',by_pc_group)]:
        for group_key,entries in sorted(blocks.items()):
            if len(entries)<2: continue
            entries=sorted(entries,key=lambda x:x[0])
            for metric,col,unit in metrics:
                # A completely empty metric has no comparison to show.
                if not any(isinstance(data[i-1][col],(int,float)) for _,indices,_ in entries for i in indices):
                    continue
                chart=book.add_chart({'type':'line'})
                for index,(series_name,indices,_) in enumerate(entries):
                    color=colors[index%len(colors)]
                    chart.add_series({'name':series_name,
                        'categories':['그래프 데이터',min(indices),25,max(indices),25],
                        'values':['그래프 데이터',min(indices),col,max(indices),col],
                        'line':{'color':color,'width':2},'smooth':False,
                        'marker':{'type':markers[index%len(markers)],'size':5,
                                  'border':{'color':color},'fill':{'color':color}}})
                chart.set_title({'name':mode+' / '+entries[0][2]+' — '+metric+' / '+group_key[0],
                                 'name_font':{'size':12}})
                chart.set_x_axis({'num_font':{'size':10,'rotation':-40}})
                chart.set_y_axis({'name':unit,'min':0,'major_gridlines':{'visible':True,'line':{'color':'#E5E7EB'}}})
                chart.set_legend({'position':'bottom','font':{'size':10}})
                chart.show_blanks_as('gap')
                chart.set_size({'width':1250,'height':560})
                sheet.insert_chart(position,0,chart)
                position+=30


def model_panels(book,dashboard,groups,summary,by_group,label,pos):
    rows=[]; pc_blocks=defaultdict(list)
    for row in summary:
        key=tuple(row[:3])
        if key not in groups: continue
        req=[r for (k,cid),rs in by_group.items() if k==key for r in rs if r['전송']]
        n=len(req)
        values=[sum(r['판정']==v for r in req)/n if n else None for v in ('적합','부적합','미평가','평가대상 아님')]
        pc_label=label(key).rsplit(' / ',2)[0]
        pc_blocks[pc_label].append((groups[key]['model']['label']+' / '+key[0][:6],*row[3:6],*values,n,.9))
    sheet=table(book,'모델 비교 그래프 데이터',('PC·GPU·모델','한국어 정상률','의뢰 방향 일치율','의미 적합률',
                      '적합 비율','부적합 비율','미평가 비율','실패·폴백 비율','전송 요청 수','90% 기준'),[])
    for pc,records in sorted(pc_blocks.items()):
        first=len(rows)+1
        for record in records:
            rows.append(record);sheet.write_row(len(rows),0,record)
        last=len(rows)
        for title,cols,stack in [('품질 비율 (잠정 포함)',[1,2,3],False),('판정 구성 비율 (잠정 포함)',[4,5,6,7],True)]:
            chart=book.add_chart({'type':'column',**({'subtype':'stacked'} if stack else {})})
            for col in cols:
                chart.add_series({'name':['모델 비교 그래프 데이터',0,col],
                                  'categories':['모델 비교 그래프 데이터',first,0,last,0],
                                  'values':['모델 비교 그래프 데이터',first,col,last,col]})
            if not stack:
                line=book.add_chart({'type':'line'})
                line.add_series({'name':'90% 기준','categories':['모델 비교 그래프 데이터',first,0,last,0],
                                 'values':['모델 비교 그래프 데이터',first,9,last,9],'line':{'dash_type':'dash'}})
                chart.combine(line)
            chart.set_title({'name':pc+' / '+title});chart.set_y_axis({'num_format':'0%','max':1})
            chart.set_x_axis({'num_font':{'size':9,'rotation':-35}})
            chart.set_size({'width':1000,'height':430});chart.show_blanks_as('gap')
            dashboard.insert_chart(pos,0,chart);pos+=23
    return pos


def final_todo(root,groups,missing,pending,research,errors):
    pcs={item['report']['_team']['pc_id'] for item in groups.values()}
    lines=[f'가져온 PC: {len(pcs)}개',f'최종 표·그래프 생성 완료: {stamp()}',
           '주 결과: 5_최종결과\\최종 결과.xlsx',
           '연구자 CSV 저장 후 평가 합산.bat을 다시 실행해야 표와 그래프에 반영됩니다.']
    unfinished=False
    for key,item in sorted(groups.items()):
        cs=[c for runs in item['conditions'].values() for c in runs]
        complete=sum(c['status'] in {'Completed','CompletedWithFailures'} for c in cs)
        unfinished |= complete<len(cs)
        lines.append(f"- {item['report']['_team']['alias']} / {item['report']['_team']['pc_id']} / {item['model']['label']}: {complete}/{len(cs)} 조건 완료")
    for name,n in missing.items(): lines.append(f'{name} 평가 누락: {n}건 · 2_평가보내기/재평가 확인')
    sample_wait=sum(None in values for values in research.values())
    lines.extend([f'연구자 판정 대기: {len(pending)}건', f'검증 표본 미작성: {sample_wait}건',f'평가 가져오기/충돌 오류: {len(errors)}건'])
    audit=load(root/'Saved/ResultsPostprocess/team-import.json')
    issues=[a for a in audit if a['result'] not in {'포함','중복'}]
    for a in issues: lines.append(f"배치 {a['batch']}: {a['result']} / {a['reason']} / {a['path']}")
    lines.append('새 평가 파일: 2_평가보내기/추가분_*/평가_*.csv · 이번에 보낼 파일 목록.txt 확인 (기존 루트 CSV 보존)')
    complete=not(unfinished or any(missing.values()) or pending or sample_wait or errors or issues)
    lines.append('완료: 주 결과 파일을 확인하세요.' if complete else '미완료 항목 있음: 최종 적용 판정 및 검증 상태를 확인하세요.')
    write_bytes(root/'결과/지금 할 일.txt',('\r\n'.join(lines)+'\r\n').encode('utf-8-sig'))
