"""Create new Excel reports from one or more completed raw batch folders."""
import argparse
import pathlib
import sys
import uuid
from datetime import datetime, timezone

import run_all_models as base
from batch_results import comparison_key, comparison_settings, read_finished_batch
from collect_system_info import workbook_rows
from export_matrix import build_data
from xlsx_report import library, summarize, write_comparison, write_model


def assemble_comparison(entries, *, precomputed=False):
    groups, batches = {}, {}
    for report, model, data, workbook in entries:
        batch_id = report['batch_id']
        pc_id = (report.get('system_info') or {}).get('pc_id')
        if batch_id not in batches:
            batches[batch_id] = dict(
                batch_id=batch_id, pc_id=pc_id, status=report['status'],
                started_utc=report.get('started_utc'), ended_utc=report.get('ended_utc'),
                directory=report.get('batch_directory', str(pathlib.Path(model['directory']).parent)),
                stage_counts=(report.get('calibration') or {}).get('stage_counts') or [],
                minimum_tps=report['plan']['minimumServerTPS'], fixture=bool(report.get('test_fixture')),
                development=bool(report.get('development_run')),
                pc_rows=workbook_rows(report.get('system_info'), report.get('runtime_version')))
        settings = comparison_settings(report, model)
        if precomputed:
            settings = {key: settings[key] for key in settings if key not in ('payload', 'unconfirmed_batch')}
        key = comparison_key(settings)
        if key not in groups:
            groups[key] = dict(number=len(groups)+1, key=key, settings=settings,
                               conditions=[c['id'] for c in model['conditions']], models=[])
        groups[key]['models'].append(dict(
            id=model['id'], label=model['label'], series=model['label'], batch_id=batch_id,
            pc_id=pc_id, metrics=data if precomputed else [row[1] for row in summarize(data)],
            statuses=[c['status'] for c in model['conditions']], file=str(workbook) if workbook else None))
    for group in groups.values():
        # Repeated measurements are separate series, and never overwrite or average one another.
        for model in group['models']:
            if sum(other['label'] == model['label'] for other in group['models']) > 1:
                model['series'] = f"{model['label']} ({model['batch_id']})"
    return list(groups.values()), list(batches.values())


def export_batches(batch_paths, output):
    reports = [read_finished_batch(path) for path in batch_paths]
    if not reports or not any(report['models'] for report in reports):
        raise ValueError('No model results were selected')
    ids = [report['batch_id'] for report in reports]
    if len(ids) != len(set(ids)):
        raise ValueError('The same batch ID was selected more than once')
    runtime = library()
    output = output.resolve()
    for report in reports:
        source = pathlib.Path(report['batch_directory'])
        if output == source or output.is_relative_to(source):
            raise ValueError('Choose an output folder outside the original batches')
    output.mkdir(parents=True, exist_ok=False)
    print(f'EXPORT_DIRECTORY={output}', flush=True)
    manifest = dict(status='Exporting', started_utc=base.utc(), sources=ids,
                    excel_engine=f'XlsxWriter {runtime.__version__}', model_workbooks=[])
    base.save_json(output / 'export_manifest.json', manifest)
    try:
        entries = []
        for report in reports:
            for model in report['models']:
                folder = output / report['batch_id'] / model['id']
                folder.mkdir(parents=True)
                file = folder / 'results.xlsx'
                data = build_data(report, model)
                write_model(file, data)
                entries.append((report, model, data, file))
                manifest['model_workbooks'].append(str(file))
                print(f"EXPORTED {model['label']} / {report['batch_id']}", flush=True)
        groups, batches = assemble_comparison(entries)
        comparison = output / '전체 모델 비교.xlsx'
        write_comparison(comparison, groups, batches)
        manifest.update(status='Saved', comparison=str(comparison), comparison_groups=groups)
        return manifest
    except BaseException as error:
        manifest.update(status='Failed', detail=str(error))
        raise
    finally:
        manifest['ended_utc'] = base.utc()
        base.save_json(output / 'export_manifest.json', manifest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batches', type=pathlib.Path, nargs='+', help='Folders with a finished summary.json')
    parser.add_argument('--output', type=pathlib.Path)
    args = parser.parse_args(argv)
    root = pathlib.Path(__file__).resolve().parents[1]
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '_excel_' + uuid.uuid4().hex[:8]
    export_batches(args.batches, args.output or root / 'Saved/BenchmarkExports' / run_id)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f'Excel export failed: {error}', file=sys.stderr, flush=True)
        sys.exit(2)
