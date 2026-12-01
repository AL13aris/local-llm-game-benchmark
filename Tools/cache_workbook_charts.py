"""Fill native chart caches omitted by the XLSX exporter; retain live cell references."""
import json
import pathlib
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from atomic_files import replace_with_retry

C='http://schemas.openxmlformats.org/drawingml/2006/chart'
S='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
ET.register_namespace('c',C)
ET.register_namespace('a','http://schemas.openxmlformats.org/drawingml/2006/main')


def main(file, expected=12):
    file=pathlib.Path(file)
    temporary=file.with_suffix('.charts.tmp.xlsx')
    counts=[]
    with zipfile.ZipFile(file) as source:
        shared=[''.join(n.itertext()) for n in ET.fromstring(source.read('xl/sharedStrings.xml'))]
        sheet=ET.fromstring(source.read('xl/worksheets/sheet2.xml'))
        cells={}
        for cell in sheet.findall('.//{'+S+'}c'):
            node=cell.find('{'+S+'}v')
            value=node.text if node is not None else None
            if cell.get('t')=='s' and value is not None:value=shared[int(value)]
            cells[cell.get('r')]=(cell.get('t'),value)
        with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED) as target:
            for info in source.infolist():
                content=source.read(info.filename)
                if re.search(r'/charts/chart\d+\.xml$',info.filename):
                    tree=ET.fromstring(content)
                    populated=[]
                    for kind in ['str','num']:
                      for ref in tree.findall('.//{'+C+'}'+kind+'Ref'):
                          formula=ref.findtext('{'+C+'}f')
                          match=re.fullmatch(r"'그래프'!\$([A-Z]+)\$(\d+):\$\1\$(\d+)",formula)
                          if not match:raise ValueError('Unexpected chart binding: '+formula)
                          column,first,last=match.group(1),int(match.group(2)),int(match.group(3))
                          cache=ref.find('{'+C+'}'+kind+'Cache')
                          for node in list(cache):
                              if node.tag!='{'+C+'}formatCode':cache.remove(node)
                          ET.SubElement(cache,'{'+C+'}ptCount',val=str(last-first+1))
                          indices=[]
                          for index,row in enumerate(range(first,last+1)):
                              cell_type,value=cells.get(f'{column}{row}',(None,None))
                              if value is None or value=='':continue
                              if kind=='num':
                                  if cell_type in ('s','str','e'):continue
                                  float(value)
                              point=ET.SubElement(cache,'{'+C+'}pt',idx=str(index))
                              ET.SubElement(point,'{'+C+'}v').text=value
                              indices.append(index)
                          if kind=='num':populated.extend(indices)
                    chart=tree.find('{'+C+'}chart')
                    blank=chart.find('{'+C+'}dispBlanksAs')
                    if blank is None:blank=ET.SubElement(chart,'{'+C+'}dispBlanksAs')
                    blank.set('val','gap')
                    scaling=tree.find('.//{'+C+'}valAx/{'+C+'}scaling')
                    minimum=scaling.find('{'+C+'}min')
                    if minimum is None:minimum=ET.SubElement(scaling,'{'+C+'}min')
                    minimum.set('val','0')
                    content=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
                    counts.append(dict(chart=info.filename,numeric_points=len(populated),numeric_indices=populated))
                target.writestr(info,content)
    if len(counts)!=expected:
        temporary.unlink()
        raise ValueError(f'Expected {expected} native charts')
    replace_with_retry(temporary, file)
    file.with_suffix(file.suffix+'.charts.verification.json').write_text(json.dumps(dict(passed=True,charts=counts),indent=2),encoding='utf-8')


if __name__=='__main__':main(sys.argv[1],int(sys.argv[2]) if len(sys.argv)>2 else 12)
