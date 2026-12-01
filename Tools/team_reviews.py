"""Import optional evaluator bundles through verified request/context correspondence."""
from collections import defaultdict
from dialogue_review import load, identity, prompt_sha256
from dialogue_judge_csv import read_judge, read_csv, FINAL_CSV, SAMPLE


def collect(root, mapping, records):
    by_pair={(e['input_id'],e['dialogue']):key for key,e in mapping.items()}
    votes={name:defaultdict(list) for name in ('GPT','Claude','연구자','표본')}
    errors=[]; provenance=[]
    for owner in sorted((root/'결과/0_팀원자료').iterdir()):
        if not owner.is_dir(): continue
        maps=list(owner.rglob('대사 평가_대응표.json'))
        receives=list(owner.rglob('평가자정보.json'))
        if not maps:
            if receives: errors.append(('가져오기',str(owner),0,'','대응표 없음: 팀원 평가 채택 안 함'))
            continue
        # One latest mapping per declared evaluation bundle; ambiguous bundles require explicit separation.
        if len(receives)!=1:
            errors.append(('가져오기',str(owner),0,'','평가자정보.json이 없거나 여러 개: 평가 묶음을 하나로 정리하세요')); continue
        receive=receives[0].parent
        research=receive.parent/'4_연구자확인'
        bundle_votes={name:defaultdict(list) for name in votes}
        bundle_provenance=[]
        try:
            source=max((load(p) for p in maps),key=lambda m:m.get('created_utc','')); metadata=load(receives[0])
            if source.get('prompt_sha256')!=prompt_sha256(): raise ValueError('평가 지시문 해시 불일치')
            translated={}
            for old,e in source['reviews'].items():
                contexts=set()
                for request in e['requests']:
                    row=records.get(identity(request))
                    if row:
                        if row['dialogue']!=e['dialogue'].strip(): raise ValueError('대응표와 원자료 대사 불일치')
                        contexts.add(row['input_id'])
                if len(contexts)!=1:
                    errors.append(('가져오기',str(maps[-1]),0,old,'입력 맥락/원자료 확인 불가')); continue
                key=by_pair.get((next(iter(contexts)),e['dialogue'].strip()))
                if key: translated[old]=key
            for judge in ('GPT','Claude'):
                info=metadata.get(judge,{})
                files=sorted((receive/judge).glob('*.csv'))
                if files and not (info.get('model') and info.get('date')):
                    raise ValueError(judge+' 모델 버전/평가 날짜 누락')
                rating,reason,issues=read_judge(files,source['reviews'],judge)
                errors.extend(issues)
                for old,value in rating.items():
                    if old in translated:
                        key=translated[old]
                        bundle_votes[judge][key].append((value,reason.get(old,''),str(owner)))
                        bundle_provenance.append((judge,key,old,str(owner),info.get('model'),info.get('date'),source['prompt_sha256']))
            for name,filename,fields in [('연구자','연구자 판정.csv',FINAL_CSV),('표본','연구자 검증 표본.csv',SAMPLE)]:
                path=research/filename
                if not path.exists(): continue
                for line,row in read_csv(path,fields):
                    values=tuple(row.get(f) or None for f in fields[1:])
                    if row['평가ID'] not in translated: continue
                    if any(v not in (None,'O','X') for v in values): raise ValueError('연구자 O/X 오류')
                    bundle_votes[name][translated[row['평가ID']]].append((values,'',str(path)))
                    bundle_provenance.append((name,translated[row['평가ID']],row['평가ID'],str(path),'연구자 입력','미수집',source['prompt_sha256']))
            for name,items in bundle_votes.items():
                for key,entries in items.items(): votes[name][key].extend(entries)
            provenance.extend(bundle_provenance)
        except (ValueError,KeyError,OSError,TypeError) as e:
            errors.append(('가져오기',str(owner),0,'',str(e)))
    return votes,errors,provenance


def combine(name, local, reasons, imported, errors):
    result=dict(local); reasons=dict(reasons)
    for key,entries in imported.items():
        candidates=[v for v,_,_ in entries]
        if key in local: candidates.append(local[key])
        merged=[]
        for column in range(2):
            values={v[column] for v in candidates if v[column] is not None}
            merged.append(next(iter(values)) if len(values)==1 else None)
            if len(values)>1:
                errors.append((name,'; '.join(p for _,_,p in entries),0,key,'출처 간 판정 충돌: 확인 필요'))
        if None in merged and name in ('GPT','Claude'):
            result.pop(key,None); reasons.pop(key,None)
        else:
            result[key]=tuple(merged)
            reasons[key]=' | '.join(r for _,r,_ in entries if r)
    return result,reasons
