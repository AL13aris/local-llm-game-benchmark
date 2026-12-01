"""Verify PC snapshots and XLSX linkage without starting UE or an LLM server."""
import argparse
import copy
import json
import pathlib
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from unittest.mock import patch

import collect_system_info as hardware
from export_matrix import HEADERS, build_data, export_model, find_spreadsheet_runtime


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def check_failures(root):
    parsed = hardware.parse_nvidia_csv('0,"GPU, test",GPU-test,123.45,32607,00000000:01:00.0\n1,Other,GPU-other,123.45,N/A,00000000:02:00.0\n')
    assert parsed[0]['name'] == 'GPU, test' and parsed[0]['memory_total_mib'] == 32607
    assert parsed[1]['memory_total_mib'] is None
    assert hardware.numeric('NaN') is None and hardware.numeric('Infinity') is None
    (root/'Engine/Build').mkdir(parents=True)
    save(root/'Engine/Build/Build.version', dict(MajorVersion=5, MinorVersion=7, PatchVersion=4))
    with patch.object(hardware, 'query_windows', side_effect=RuntimeError('CIM unavailable')), \
         patch.object(hardware, 'query_nvidia', side_effect=RuntimeError('GPU tool unavailable')), \
         patch.object(hardware, 'query_power_plan', side_effect=RuntimeError('power tool unavailable')):
        unavailable = hardware.collect_system_info(root, root)
    assert unavailable['collection_status'] == 'Partial' and len(unavailable['errors']) == 3
    failed_rows = hardware.workbook_rows(unavailable)
    assert next(r[2] for r in failed_rows if r[:2] == ['RAM','장착 모듈 용량 합계']) == '미수집'
    assert next(r[2] for r in failed_rows if r[:2] == ['GPU','전용 VRAM']) == '미수집'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=pathlib.Path, required=True,
                        help='Previously captured live PC snapshot; never added to historical experiment batches')
    args = parser.parse_args()
    root = pathlib.Path(__file__).resolve().parents[1]
    plan = json.loads((root/'Config/BenchmarkMatrix.json').read_text(encoding='utf-8-sig'))
    snapshot = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
    folder = root/'Saved/Validation'/('PCInfo_'+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    check_failures(folder/'unavailable_hardware_fixture')
    save(folder/'system_info.json', snapshot)
    model = dict(id='TEST_PC_INFO_ONLY', label='PC 정보 저장 검증 — LLM 요청 없음', directory=str(folder),
                 export_directory=str(folder/'not_exported'),
                 conditions=[dict(c, status='NotRunSystemInfoValidation') for c in plan['conditions']])
    report = dict(batch_id=folder.name, development_run=True, test_fixture=True, null_rhi=False,
                  plan=plan, runtime_version='Not run (PC information export validation)', request_client_sha256=None,
                  system_info=snapshot, system_info_file=str(folder/'system_info.json'), models=[model])
    # Re-export must use the saved PC even if run later on a different machine.
    with patch.object(hardware, 'collect_system_info', side_effect=AssertionError('Unexpected live collection during export')), \
         patch.object(hardware, 'query_windows', side_effect=AssertionError('Unexpected live query during export')), \
         patch.object(hardware, 'query_nvidia', side_effect=AssertionError('Unexpected live query during export')):
        data = build_data(report, model)
        another_model = dict(model, id='TEST_SECOND_MODEL')
        second = build_data(report, another_model)
        assert second['system_info_rows'] == data['system_info_rows']
        assert all(row[HEADERS.index('PC ID')] == snapshot['pc_id'] for row in second['main'])
        old_report = copy.deepcopy(report)
        old_report.pop('system_info'); old_report.pop('system_info_file')
        old = build_data(old_report, model)
        assert old['pc_id'] is None and old['system_info_rows'][0][2] == '미수집'
        assert all(row[HEADERS.index('PC ID')] is None for row in old['main'])
        save(folder/'summary.json', report)
        output = export_model(root, report, model, find_spreadsheet_runtime(root), preview=True)

    ns = {'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(output) as archive:
        strings = [''.join(node.itertext()) for node in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
        workbook = ET.fromstring(archive.read('xl/workbook.xml'))
        sheets = [s.attrib['name'] for s in workbook.findall('s:sheets/s:sheet', ns)]
        assert sheets == ['조건 요약','그래프','본 요청','워밍업 및 판정','HTTP 시도','실행 조건','PC 정보']

        def cells(sheet):
            tree = ET.fromstring(archive.read(f'xl/worksheets/sheet{sheet}.xml'))
            result = {}
            for cell in tree.findall('.//s:c', ns):
                assert cell.get('t') != 'e' or (sheet==2 and cell.get('r','').startswith(('AA','AB','AC','AD','AE','AF')) and cell.findtext('s:v',namespaces=ns)=='#N/A'), cell.attrib
                value = cell.find('s:v', ns)
                if value is None: continue
                kind = cell.get('t')
                result[cell.attrib['r']] = strings[int(value.text)] if kind == 's' else value.text if kind in ('str','d','e') else float(value.text)
            return result

        pc = cells(7)
        for index, row in enumerate(data['system_info_rows'], 2):
            for col, expected in zip('ABCDE', row):
                actual = pc.get(f'{col}{index}')
                if row[1] == '수집 시각 (UTC)' and col == 'C':
                    assert abs((datetime.fromisoformat(actual.replace('Z','+00:00')) - datetime.fromisoformat(expected)).total_seconds()) < .001
                else:
                    assert actual == expected, (index, col, expected, actual)
        main_rows = cells(3)
        assert HEADERS[-1] == 'PC ID' and len(HEADERS) == 39
        assert main_rows['AM1'] == 'PC ID'
        for index in range(2, 1602):
            assert main_rows[f'AM{index}'] == snapshot['pc_id']
            assert main_rows[f'G{index}'] == 'NotRun'
            assert main_rows.get(f'L{index}') is None  # No fabricated generation speed.
        for index in range(1, 8): cells(index)
    checks = dict(passed=True, actual_llm_requests=0, pc_id=snapshot['pc_id'],
                  collection_status=snapshot['collection_status'], pc_snapshot_roundtrip=True,
                  all_model_snapshots_identical=True, historical_export_does_not_collect=True,
                  missing_metrics_remain_unknown=True, nvidia_large_and_unknown_vram=True,
                  workbook_sheets=sheets, main_rows_with_pc_id=1600, formula_errors=0)
    save(folder/'verification.json', checks)
    print('PC_INFO_CHECK_PASSED='+str(folder), flush=True)


if __name__ == '__main__': main()
