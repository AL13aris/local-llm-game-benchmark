"""Read evaluator input from ordinary Excel files using the standard library."""
import posixpath
import re
import zipfile
from xml.etree import ElementTree as ET


def worksheet(path, name):
    with zipfile.ZipFile(path) as archive:
        def xml(member):
            return ET.fromstring(archive.read(member))

        def string(element):
            raw = ''.join(t.text or '' for t in element.findall('./{*}t') +
                          element.findall('./{*}r/{*}t'))
            return re.sub(r'_x([0-9A-Fa-f]{4})_', lambda match: chr(int(match[1], 16)), raw)

        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            strings = [string(element) for element in xml('xl/sharedStrings.xml')]
        relations = {rel.attrib['Id']: rel.attrib['Target']
                     for rel in xml('xl/_rels/workbook.xml.rels')}
        for sheet in xml('xl/workbook.xml').findall('./{*}sheets/{*}sheet'):
            if sheet.attrib['name'] == name:
                relation = next(value for key, value in sheet.attrib.items() if key.endswith('}id'))
                target = relations[relation]
                member = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
                break
        else:
            raise ValueError(f'{path}: missing sheet {name!r}')
        for row in xml(member).findall('./{*}sheetData/{*}row'):
            values = {}
            for cell in row.findall('{*}c'):
                column = re.match(r'[A-Z]+', cell.attrib['r']).group()
                kind = cell.get('t')
                value = cell.findtext('{*}v')
                if cell.find('{*}f') is not None or kind == 'e':
                    raise ValueError(f'{path}: invalid input in {name}!{cell.attrib["r"]}')
                if kind == 's':
                    value = strings[int(value)]
                elif kind == 'inlineStr':
                    value = string(cell.find('{*}is'))
                values[column] = value
            yield values

