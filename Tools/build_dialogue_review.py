"""Build the package's blind evaluation files, optionally appending new dialogues."""
import argparse
import hashlib
import re
import pathlib
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from dialogue_review import PROMPT, RULES, build, load, prompt_sha256, read_batches, identity
from result_layout import copy_file, layout, result_lock, save_json, write_bytes
from dialogue_judge_csv import BLIND, read_csv, read_judge, write_csv

MAPPING = '대사 평가_대응표.json'


def latest(evaluator):
    history = sorted((evaluator/'누적').glob(f'*/{MAPPING}'))
    base = evaluator/MAPPING
    return history[-1] if history else base if base.exists() else None


def update(root, paths, batches, snapshot, append, batch_size=50):
    private = root/'Saved/ResultsPostprocess/평가생성'
    legacy = root/'Saved/DialogueReview/연구자/대응표'
    path = latest(private) or latest(legacy)
    previous = load(path) if path else None
    migrated = False
    if previous and not previous.get('context_schema'):
        records = snapshot[0]
        for key, entry in previous['reviews'].items():
            contexts = {records[identity(r)]['input_id'] for r in entry['requests'] if identity(r) in records}
            if len(contexts) != 1:
                raise ValueError(f'기존 평가 {key}의 입력 맥락을 유일하게 복원할 수 없습니다. 원자료를 확인하세요.')
            entry['input_id'] = next(iter(contexts))
        registry=dict(previous.get('id_registry',{}))
        registry.update({key: [e['input_id'], e['dialogue']] for key,e in previous['reviews'].items()})
        previous['id_registry']=registry
        previous['context_schema'] = 1
        migrated = True
    if previous and not append:
        raise ValueError('이미 평가 파일이 있습니다. 새 대사만 추가하려면 --append를 사용하세요.')
    hashes = snapshot[2]
    if previous:
        if previous.get('prompt_sha256') != prompt_sha256():
            raise ValueError('기존 대응표의 평가 지시문 해시가 다릅니다.')
        if any(any(hashes.get(batch, {}).get(name) != digest
                   for name, digest in files.items() if name != 'summary.json')
               for batch, files in previous['source_sha256'].items()):
            raise ValueError('이전 대응표의 배치가 누락되었거나 원자료가 변경되었습니다.')
    if not previous or migrated or previous['source_sha256'] != hashes:
        if previous:
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            target = private/'누적'/f'{stamp}_{uuid4().hex[:8]}'
        else:
            target = private
        current = build(SimpleNamespace(batches=batches, output=target, rules=RULES, batch_size=batch_size,
                        shuffle_seed=previous['shuffle_seed'] if previous else 42071), snapshot, previous)
    else:
        current = previous
    old_send = root/'Saved/DialogueReview/평가자용'
    added = []
    if latest(legacy):
        added.extend(publish_chunks(old_send, paths['send'], legacy))
    added.extend(publish_chunks(private, paths['send']))
    prompt = paths['send']/'평가 지시문.txt'
    if not prompt.exists() or prompt.read_bytes() != PROMPT.read_bytes():
        copy_file(PROMPT, prompt)
    write_send_index(root, paths['send'], current['reviews'], added=added)
    return current


def review_chunks(send):
    return sorted((p for p in send.rglob('평가_*.csv') if re.fullmatch(r'평가_\d+\.csv',p.name)),
                  key=lambda p:(int(p.stem.split('_')[-1]),str(p)))


def publish_chunks(private, send, legacy=None):
    existing = [(int(match[1]), path) for path in review_chunks(send)
                if (match := re.fullmatch(r'평가_(\d+)\.csv', path.name))]
    hashes = {hashlib.sha256(path.read_bytes()).digest() for _, path in existing}
    next_id = max((number for number, _ in existing), default=0) + 1
    snapshots = [private, *sorted((private/'누적').glob('*'))]
    added = []
    for snapshot in snapshots:
        manifest = (legacy/snapshot.relative_to(private) if legacy else snapshot)/MAPPING
        if not manifest.is_file():
            continue
        destination = None
        for chunk in sorted((snapshot/'평가 CSV 분할').glob('*.csv')):
            digest = hashlib.sha256(chunk.read_bytes()).digest()
            if digest not in hashes:
                if destination is None:
                    # A stable source fingerprint resumes a partially copied group safely.
                    marker=hashlib.sha256(manifest.read_bytes()).hexdigest()
                    destination=next((folder for folder in send.glob('추가분_*') if folder.is_dir()
                                      and (folder/'생성 식별자.txt').exists()
                                      and (folder/'생성 식별자.txt').read_text(encoding='utf-8')==marker),None)
                    if destination is None:
                        number=max((int(m[1]) for folder in send.glob('추가분_*')
                                    if (m:=re.fullmatch(r'추가분_(\d+)',folder.name))),default=0)+1
                        destination=send/f'추가분_{number:03d}'
                        destination.mkdir()
                        write_bytes(destination/'생성 식별자.txt',marker.encode())
                    copy_file(PROMPT,destination/'평가 지시문.txt')
                target=destination/f'평가_{next_id:03d}.csv'
                copy_file(chunk,target)
                added.append(target)
                hashes.add(digest)
                next_id += 1
    return added


def write_send_index(root, send, mapping, *, added=None, ratings=None):
    """Keep prior files immutable; list new groups and their remaining judge work."""
    state=root/'Saved/ResultsPostprocess/review-additions.json'
    state.parent.mkdir(parents=True,exist_ok=True)
    history=load(state) if state.exists() else {'latest_files':[], 'new_files':[]}
    if added is not None:
        history['new_files']=[p.relative_to(send).as_posix() for p in added]
        if added: history['latest_files']=history['new_files'][:]
        save_json(state,history)
    if ratings is None:
        receive=send.parent/'3_평가받기'
        ratings={name:read_judge(sorted((receive/name).glob('*.csv')),mapping,name)[0]
                 for name in ('GPT','Claude')}
    rows=[];pending=[];legacy=0
    for path in review_chunks(send):
        ids={row['평가ID'] for _,row in read_csv(path,BLIND)} & mapping.keys()
        counts=[len(ids-ratings[name].keys()) for name in ('GPT','Claude')]
        relative=path.relative_to(send).as_posix()
        rows.append((relative,len(ids),*counts,'기존 파일' if path.parent==send else '추가분'))
        if any(counts):
            if path.parent==send: legacy+=1
            else: pending.append(f'- {relative} · GPT {counts[0]}건 / Claude {counts[1]}건 남음')
    lines=[f'이번 생성/검색에서 추가한 평가 파일: {len(history["new_files"])}개',
           '기존 평가 CSV는 이동·수정하지 않았습니다.',
           '최근 생성한 추가분: '+(', '.join(history['latest_files']) or '없음'),'',
           '추가분 중 평가를 보낼 파일 (평가자별 남은 수):',*(pending or ['없음']), '',
           f'기존 루트 파일 중 결과 미수신 파일: {legacy}개 (평가 파일 목록.csv 및 재평가 폴더 확인)',
           '각 추가분 폴더의 평가 CSV와 평가 지시문.txt를 보내세요. 생성 식별자.txt는 관리용입니다.',
           '일부만 미평가인 파일은 재평가 폴더의 해당 평가자용 CSV로 누락분만 보내세요.',
           '받은 CSV는 기존 3_평가받기/GPT 또는 Claude에 넣고 평가 합산.bat을 다시 실행하세요.',
           'PC·모델·출처 정보는 평가 CSV에 추가하지 않습니다.']
    write_bytes(send/'이번에 보낼 파일 목록.txt',('\r\n'.join(lines)+'\r\n').encode('utf-8-sig'))
    write_csv(send/'평가 파일 목록.csv',('상대 경로','활성 평가 수','GPT 미수신 수','Claude 미수신 수','구분'),rows)


def main():
    from merge_dialogue_review import discover
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--append', action='store_true')
    parser.add_argument('--batch-size', type=int, default=50)
    parser.add_argument('--root', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error('--batch-size는 1 이상이어야 합니다.')
    root = args.root.resolve()
    try:
        with result_lock(root):
            paths = layout(root)
            reports = dict(discover(root)[0])
            if not reports:
                raise ValueError('완료된 모델 배치가 없습니다.')
            batches = list(reports)
            update(root, paths, batches, read_batches(batches, snapshots=reports), args.append, args.batch_size)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
