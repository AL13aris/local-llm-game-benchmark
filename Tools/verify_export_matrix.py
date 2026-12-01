"""Synthetic workbook regression: distinct data per option, skipped blanks, cached formulas and labels."""
import json
import pathlib
import subprocess
import uuid
import xml.etree.ElementTree as ET
import zipfile
from export_matrix import HEADERS, find_spreadsheet_runtime
from matrix_plan import render_settings


def main():
    root=pathlib.Path(__file__).resolve().parents[1]
    plan=json.loads((root/'Config/BenchmarkMatrix.json').read_text(encoding='utf-8'))
    folder=root/'Saved/Validation'/('ExcelOptions_'+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    data=dict(model='TEST_OPTION_EXPORT',fixture=True,development=True,headers=HEADERS,
              main=[],preparation=[],attempts=[],metadata=[['자료','합성 검증 자료. 실제 모델 측정이 아님.']],conditions=[])
    for i,c in enumerate(plan['conditions']):
        for ordinal in range(100):
            row=[None]*len(HEADERS)
            def setv(name,value): row[HEADERS.index(name)]=value
            setv('모델',data['model']);setv('조건',c['id']);setv('맵',c['mapLabel']);setv('그래픽 옵션',c['optionLabel'])
            setv('조건 내 번호',ordinal+1)
            sent=ordinal<i  # Different count per option; first condition intentionally all skipped.
            setv('상태','Succeeded' if sent else 'NotRun');setv('요청 전송 (1/0)',int(sent));setv('LLM 성공 (1/0)',int(sent))
            setv('첫 시도 유효 TPS',10+i if sent else None);setv('첫 시도 유효 TTFT (s)',.1+i/100 if sent else None)
            setv('샘플 구간 UE FPS',59-i if sent else None)
            settings=render_settings(plan,c)
            for header,key in [('품질 단계 (0~3)','qualityLevel'),('렌더 비율 (%)','screenPercentage'),('FPS 제한 (0=해제)','maxFPS')]:setv(header,settings[key])
            data['main'].append(row)
        data['conditions'].append(dict(id=c['id'],map=c['mapLabel'],option=c['optionLabel'],status='SyntheticVerification',
            boxes=c['boxes'],graphics=render_settings(plan,c),baseline=dict(fps=60-i/10,gpu_median_by_uuid={'TEST_GPU':15+i},gpu_memory_peak_mib=1000+i),
            eligibility='Synthetic',resource_status='Synthetic'))
    source=folder/'excel_data.json';source.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    runtime=find_spreadsheet_runtime(root)
    output=folder/'results.xlsx'
    subprocess.run([runtime['node'],str(root/'Tools/export_matrix.mjs'),str(source),str(output),runtime['nodeModules'],'--preview'],check=True,timeout=180)
    ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(output) as z:
        strings=ET.fromstring(z.read('xl/sharedStrings.xml'))
        texts=[''.join(node.itertext()) for node in strings]
        summary=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        cells={c.attrib['r']:c for c in summary.findall('.//s:c',ns)}
        def value(address):
            c=cells.get(address)
            if c is None:return None
            v=c.find('s:v',ns)
            if v is None:return None
            if c.get('t')=='s': return texts[int(v.text)]
            if c.get('t')=='str': return v.text
            return float(v.text)
        for i,c in enumerate(plan['conditions']):
            r=i+6
            assert [value(f'{col}{r}') for col in 'ABC']==[c['id'],c['mapLabel'],c['optionLabel']]
            assert [value(f'{col}{r}') for col in 'EFGHI']==[100,i,i,100-i,i]
            assert value(f'J{r}')==('미측정' if i==0 else 10+i)
            assert value(f'Q{r}')==60-i/10 and value(f'R{r}')==15+i
            assert [value(f'{col}{r}') for col in 'TUV']==[render_settings(plan,c)[key] for key in ('screenPercentage','maxFPS','qualityLevel')]
        for name in z.namelist():
            if name.startswith('xl/worksheets/sheet') and name.endswith('.xml'):
                tree=ET.fromstring(z.read(name))
                assert not [c for c in tree.findall('.//s:c',ns) if c.get('t')=='e'],name
    (folder/'verification.json').write_text(json.dumps(dict(passed=True,synthetic_only=True,conditions=16,main_rows=1600,distinct_summary_values=True,baseline_values=True,map_option_labels=True)),encoding='utf-8')
    print('EXCEL_OPTION_CHECK_PASSED='+str(folder),flush=True)


if __name__=='__main__':main()
