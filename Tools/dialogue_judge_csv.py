"""CSV interchange and stratified research sampling for dialogue judgments."""
import csv
import random
import uuid
from collections import Counter, defaultdict

from atomic_files import replace_with_retry

BLIND = ('평가ID', '의뢰유형', '의뢰설명', '품목', '대사')
JUDGE = ('평가ID', '한국어정상(O/X)', '의뢰방향(O/X)', '이유')
FINAL_CSV = ('평가ID', '최종판정_한국어정상', '최종판정_의뢰방향')
ERRORS = ('평가자', '파일', '행', '평가ID', '오류')
SAMPLE = ('평가ID', '한국어정상(O/X)', '의뢰방향(O/X)')


def write_csv(path, headers, rows):
    temporary = path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        with temporary.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(headers)
            writer.writerows(rows)
        replace_with_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_csv(path, required):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not set(required) <= set(headers):
            raise ValueError(f'{path}: 필요한 CSV 열: {", ".join(required)}')
        for row in reader:
            yield reader.line_num, row


def judgment(values):
    return tuple((value or '').strip() or None for value in values)


def read_judge(files, allowed, name):
    ratings, reasons, errors, seen = {}, {}, [], set()
    for path in files:
        for line, row in read_csv(path, JUDGE):
            key = (row.get(JUDGE[0]) or '').strip()
            problem = []
            votes = judgment(row.get(field) for field in JUDGE[1:3])
            if key not in allowed:
                problem.append('없는 평가ID')
            if key in seen:
                problem.append('중복 평가ID (모든 해당 행 무효)')
                ratings.pop(key, None)
                reasons.pop(key, None)
            seen.add(key)
            if None in row or any(row.get(field) is None for field in JUDGE):
                problem.append('열 수 불일치')
            if any(vote not in {'O', 'X'} for vote in votes):
                problem.append('O/X 이외의 판정 또는 공란')
            if problem:
                errors.append((name, str(path), line, key, ', '.join(problem)))
                continue
            ratings[key] = votes
            reasons[key] = row[JUDGE[3]].strip()
    return ratings, reasons, errors


def read_research(path, fields, allowed):
    ratings, seen = {}, set()
    for line, row in read_csv(path, fields):
        key = (row.get(fields[0]) or '').strip()
        votes = judgment(row.get(field) for field in fields[1:])
        if (key not in allowed or key in seen or None in row or
                any(row.get(field) is None for field in fields) or
                any(vote not in {None, 'O', 'X'} for vote in votes)):
            raise ValueError(f'{path}:{line}: invalid research row for {key!r}')
        seen.add(key)
        ratings[key] = votes
    return ratings


def balanced_sample(mapping, votes, limit, seed):
    strata = defaultdict(set)
    for key, entry in mapping.items():
        left, right = votes[key]
        agreed = left == right and None not in left
        for model in {request['model_id'] for request in entry['requests']}:
            candidates = strata[model, entry['input_id']]
            if agreed:
                candidates.add(key)
    # Every model/input contributes the same count. A shared dialogue is exported once.
    size = min([limit, *(len(keys) for keys in strata.values())]) if strata else 0
    rng = random.Random(seed)
    selected, allocations = set(), []
    for (model, input_id), keys in sorted(strata.items()):
        chosen = rng.sample(sorted(keys), size)
        selected.update(chosen)
        allocations.append((model, input_id, len(keys), size, ', '.join(chosen)))
    ordered = sorted(selected)
    rng.shuffle(ordered)
    return ordered, allocations


def validation_summary(selected, votes, human, fields):
    counts = Counter()
    for key in selected:
        reference = votes[key][0]
        answer = human.get(key, (None, None))
        for field, actual, expected in zip(fields, answer, reference):
            if actual is not None:
                counts[field, 'n'] += 1
                counts[field, 'matched'] += int(actual == expected)
        if None not in answer:
            counts['두 항목 모두', 'n'] += 1
            counts['두 항목 모두', 'matched'] += int(answer == reference)
    for field in (*fields, '두 항목 모두'):
        n, matched = counts[field, 'n'], counts[field, 'matched']
        yield field, len(selected), n, matched, matched/n if n else None
