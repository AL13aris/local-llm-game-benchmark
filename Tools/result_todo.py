"""Write the next-action checklist from published measurements and current judgments."""
import hashlib
import json

from dialogue_judge_csv import BLIND, FINAL_CSV, SAMPLE, read_csv, read_judge
from dialogue_review import load
from result_layout import save_json, write_bytes


def researcher_answers(path, fields):
    if not path.exists():
        return {}
    return {row['평가ID']: tuple(row.get(field) for field in fields[1:])
            for _, row in read_csv(path, fields) if row.get('상태') != '이전'}


def update_todo(root, paths, mapping, *, final_fresh=False):
    registry = root/'Config/BenchmarkModels.json'
    models = {m['id']: m.get('label', m['id']) for m in load(registry)['models']
              if m.get('enabled', True)} if registry.exists() else {}
    catalog = paths['measure']/'측정 목록.csv'
    representatives = {row['모델 ID']: row for _, row in read_csv(catalog, ('모델 ID', '대표 여부'))
                       if row['대표 여부'] == '대표'} if catalog.exists() else {}
    models.update({key: row['모델'] for key, row in representatives.items()})
    counts = {key: int(row['완료 조건 수']) for key, row in representatives.items()}
    if catalog.exists():
        rows=[row for _,row in read_csv(catalog,('모델 ID','대표 여부')) if row['대표 여부']=='대표']
        if rows and all(row.get('PC ID') for row in rows):
            pcs={row['PC ID']:row.get('PC 별칭',row['PC ID']) for row in rows}
            models={(pc,mid):f'{alias} / {pc} / {label}' for pc,alias in pcs.items() for mid,label in models.items()}
            counts={}
            for row in rows:
                base=(row['PC ID'],row['모델 ID'])
                key=(*base,row.get('설정 그룹',''))
                models.pop(base,None)
                models[key]=f"{row.get('PC 별칭','')} / {row['PC ID']} / {row['모델']} / {row.get('설정 그룹','')[:8]}"
                counts[key]=int(row['완료 조건 수'])
    pending_models = [label for key, label in models.items() if counts.get(key, 0) < 16]
    lines = [f'측정 완료 모델: {len(models)-len(pending_models)}/{len(models)}',
             '남은 모델: ' + (', '.join(pending_models) or '없음')]
    lines += [f'- {models[key]}: 16조건 중 {count}조건 완료, 나머지 재측정 필요'
              for key, count in counts.items() if 0 < count < 16]
    votes = {}
    to_send = []
    from build_dialogue_review import review_chunks
    chunks = {path.relative_to(paths['send']).as_posix(): {row['평가ID'] for _, row in read_csv(path, BLIND)}
              for path in review_chunks(paths['send'])}
    for name in ('GPT', 'Claude'):
        ratings, _, errors = read_judge(sorted((paths['receive']/name).glob('*.csv')), mapping, name)
        votes[name] = ratings
        missing = [filename for filename, keys in chunks.items() if keys & (mapping.keys() - ratings.keys())]
        to_send.extend(missing)
        lines.append(f'{name} 결과 대기/오류: {len(mapping)-len(ratings)}건 · '
                     + (', '.join(missing) or '해당 파일 없음'))
        if errors:
            lines.append(f'- {name} 형식 오류 또는 중복: {len(errors)}행')
        reevaluate = sorted(paths['send'].joinpath('재평가').glob(f'{name}_재평가_*.csv'))
        if missing and reevaluate:
            lines.append(f'- 최근 재평가 파일: {reevaluate[-1].name}')
    lines.append('평가 보내기 후보: ' + (', '.join(dict.fromkeys(to_send)) or '없음'))
    gpt, claude = votes['GPT'], votes['Claude']
    final = researcher_answers(paths['research']/'연구자 판정.csv', FINAL_CSV)
    waiting = sum(any(a != b and answer not in ('O', 'X')
                      for a, b, answer in zip(gpt[key], claude[key], final.get(key, (None, None))))
                  for key in gpt.keys() & claude.keys())
    validation = researcher_answers(paths['research']/'연구자 검증 표본.csv', SAMPLE)
    unanswered = sum(any(v not in ('O', 'X') for v in values) for values in validation.values())
    lines += [f'연구자 판정 대기: {waiting}건', f'검증 표본 미작성: {unanswered}건']
    if not validation and gpt.keys() & claude.keys():
        lines.append('검증 표본은 평가 합산 실행 시 갱신됩니다.')
    inputs = [paths['receive']/'평가자정보.json', *(paths['research']/name for name in
              ('연구자 판정.csv', '연구자 검증 표본.csv'))]
    inputs.extend(path for name in ('GPT', 'Claude') for path in sorted((paths['receive']/name).glob('*.csv')))
    source_signature = hashlib.sha256(json.dumps(mapping, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    fingerprint = {'mapping': source_signature, 'inputs': {str(path.relative_to(root)): hashlib.sha256(
        path.read_bytes()).hexdigest() for path in inputs if path.exists()}}
    final_state = root/'Saved/ResultsPostprocess/final-inputs.json'
    if final_fresh:
        save_json(final_state, fingerprint)
    final_current = (paths['final']/'최종 결과.xlsx').is_file() and final_state.is_file() and load(final_state) == fingerprint
    if (final_current and models and not pending_models and mapping and
            len(gpt) == len(claude) == len(mapping) and not waiting and not unanswered):
        lines.append('완료: 5_최종결과\\최종 결과.xlsx를 논문에 사용')
    else:
        lines.append('평가 합산.bat을 실행하면 연구자 확인 파일과 최종 결과가 갱신됩니다.')
    write_bytes(root/'결과/지금 할 일.txt', ('\r\n'.join(lines)+'\r\n').encode('utf-8-sig'))
