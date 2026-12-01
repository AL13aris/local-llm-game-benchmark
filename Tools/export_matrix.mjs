import fs from 'node:fs/promises';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const [input, output, modules, preview] = process.argv.slice(2);
const require = createRequire(path.join(path.dirname(modules), 'benchmark-export.cjs'));
const { Workbook, SpreadsheetFile } = await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
const data = JSON.parse(await fs.readFile(input, 'utf8'));
if(data.comparison) {
  const {buildComparison}=await import('./comparison_workbook.mjs');
  await buildComparison({Workbook,SpreadsheetFile,data,output,preview});
  process.exit(0);
}
const conditionCount = data.conditions.length;
const lastSummary = 5 + conditionCount;
const wb = Workbook.create();
const summary = wb.worksheets.add('조건 요약');
const graphs = wb.worksheets.add('그래프');
const main = wb.worksheets.add('본 요청');
const prep = wb.worksheets.add('워밍업 및 판정');
const attempts = wb.worksheets.add('HTTP 시도');
const settings = wb.worksheets.add('실행 조건');
const computer = wb.worksheets.add('PC 정보');
const safe = v => typeof v === 'string' && /^[=+@]/.test(v) ? "'" + v : v;
function column(index) { let s=''; for(let n=index+1;n;n=Math.floor((n-1)/26)) s=String.fromCharCode(65+(n-1)%26)+s; return s; }
const field = name => data.headers.indexOf(name);
const col = name => column(field(name));
function table(sheet, headers, rows, name) {
  const matrix = [headers, ...rows].map(row => row.map(safe));
  const range = sheet.getRangeByIndexes(0, 0, matrix.length, headers.length);
  range.values = matrix;
  range.format.font = { name: 'Arial', size: 10 };
  range.format.columnWidth = 19;
  range.format.rowHeight = 23;
  range.format.verticalAlignment = 'center';
  sheet.getRangeByIndexes(0, 0, 1, headers.length).format = {
    fill: '#26374B', font: { name: 'Arial', size: 10, bold: true, color: '#FFFFFF' }, wrapText: true, rowHeight: 42,
  };
  let column = '', n = headers.length;
  while (n) { n--; column = String.fromCharCode(65 + n % 26) + column; n = Math.floor(n / 26); }
  if (rows.length) sheet.tables.add(`A1:${column}${matrix.length}`, true, name);
  sheet.freezePanes.freezeRows(1);
  sheet.showGridLines = false;
  return range;
}
table(main, data.headers, data.main, 'MainRequests');
table(prep, [...data.headers, '준비 단계'], data.preparation, 'PreparationRequests');
table(attempts, ['모델', '조건', '맵', '그래픽 옵션', '요청 ID', '시도 번호', 'HTTP', '형식 검증 통과', '오류', '서버 TPS', 'TTFT (s)', '출력 토큰', '생성시간 (ms)', '입력 토큰', '캐시 토큰', '종료 사유', '원본 요청 파일', '원본 응답 파일'], data.attempts, 'HttpAttempts');
table(settings, ['항목', '값'], data.metadata, 'ExperimentSettings');
const computerRows=data.system_info_rows??[['기록','수집 상태','미수집',null,'이 배치에 PC 정보가 저장되지 않았음']];
table(computer, ['구분','항목','값','단위','출처 및 설명'], computerRows, 'ComputerSpecifications');
computer.getRange(`A1:A${computerRows.length+1}`).format.columnWidth=22;
computer.getRange(`B1:B${computerRows.length+1}`).format.columnWidth=30;
computer.getRange(`C1:C${computerRows.length+1}`).format.columnWidth=62;
computer.getRange(`D1:D${computerRows.length+1}`).format.columnWidth=10;
computer.getRange(`E1:E${computerRows.length+1}`).format.columnWidth=58;
computer.getRange(`C2:E${computerRows.length+1}`).format.wrapText=true;
for(let i=0;i<computerRows.length;i++) {
  const row=computerRows[i];
  const lines=Math.max(Math.ceil(String(row[2]??'').length/60),Math.ceil(String(row[4]??'').length/56));
  computer.getRange(`A${i+2}:E${i+2}`).format.rowHeight=Math.max(28,lines*14+12);
  if(typeof row[2]==='number') computer.getRange(`C${i+2}`).format.numberFormat=row[3]==='GiB'?'0.00':'#,##0';
  if(row[1]==='수집 시각 (UTC)') computer.getRange(`C${i+2}`).format.numberFormat='yyyy-mm-dd hh:mm:ss.000';
}
settings.getRange(`A1:A${data.metadata.length+1}`).format.columnWidth = 30;
settings.getRange(`B1:B${data.metadata.length+1}`).format.columnWidth = 100;
settings.getRange(`B2:B${data.metadata.length+1}`).format.wrapText = true;
settings.getRange(`A2:B${data.metadata.length+1}`).format.rowHeight = 36;
for (let i=0;i<data.metadata.length;i++) {
  const height=Math.max(36, Math.ceil(String(data.metadata[i][1]??'').length/100)*13+12);
  settings.getRange(`A${i+2}:B${i+2}`).format.rowHeight=height;
  if(data.metadata[i][0]==='PC 정보 수집 시각') settings.getRange(`B${i+2}`).format.numberFormat='yyyy-mm-dd hh:mm:ss.000';
}
for (const sheet of [main, prep]) {
  const n = sheet === main ? data.main.length : data.preparation.length;
  if (n) {
    for (const name of ['첫 시도 유효 TPS','첫 시도 유효 TTFT (s)','LLM 준비시간 (s)','첫 시도 생성시간 (ms)','맵 로딩 및 안정화 (s)']) {
      const c=col(name); sheet.getRange(`${c}2:${c}${n+1}`).format.numberFormat='0.000';
    }
    for (const name of ['GPU 사용률 평균 (%)','GPU 전체 메모리 최대 (MiB)','서버 RAM 최대 (MiB)','UE RAM 최대 (MiB)','샘플 구간 UE FPS','깨어 있는 물리 상자 평균']) {
      const c=col(name); sheet.getRange(`${c}2:${c}${n+1}`).format.numberFormat='0.00';
    }
  }
  sheet.getRange('A1:A10').format.columnWidth = 29;
  sheet.getRange('B1:B10').format.columnWidth = 25;
  sheet.getRange('C1:C10').format.columnWidth = 15;
  sheet.getRange('D1:D10').format.columnWidth = 25;
  sheet.getRange('G1:H10').format.columnWidth = 28;
  sheet.getRange('S1:S10').format.columnWidth = 64;
  sheet.getRange('Y1:AC10').format.columnWidth = 32;
  sheet.getRange('AK1:AK10').format.columnWidth = 32;
  sheet.getRange('AM1:AM10').format.columnWidth = 28;
}
attempts.getRange('B1:B8').format.columnWidth=25;
attempts.getRange('D1:D8').format.columnWidth=25;
attempts.getRange('E1:E8').format.columnWidth=37;
const headers = ['조건 ID', '맵', '그래픽 옵션', '진행 상태', '계획', '실행', 'LLM 성공', '미실행', '유효 TPS 수', '평균 TPS', '중앙 TPS', '평균 TTFT (s)', '평균 준비시간 (s)', '평균 샘플 FPS', 'GPU 평균 (%)', 'GPU 최대 (MiB)', 'UE 단독 FPS', 'UE 단독 GPU 중앙값 (%)', 'UE 단독 GPU 최대 (MiB)', '렌더 비율 (%)', 'FPS 제한 (0=해제)', '품질 단계 (0~3)', '물리 상자', '속도 판정', '자원 수집'];
summary.getRange('A2').values = [[data.model + ` · ${conditionCount}조건 비교`]];
summary.getRange('A2:Y2').format.font = { name: 'Arial', size: 16, bold: true };
summary.getRange('A2:Y2').format.rowHeight = 28;
summary.getRange('A3').values = [[data.fixture ? '검증 자료 — 실제 모델 성능 결과 아님' : data.development ? '개발 확인 실행 — 논문 본측정과 구분' : '본측정 실행']];
summary.getRange('A3:Q3').format.font = { name: 'Arial', size: 11, color: '#7C4A17' };
summary.getRange('A4').values=[[`PC ID: ${data.pc_id??'미수집'} (하드웨어와 운영체제 상세는 PC 정보 시트)`]];
summary.getRange('A4:Y4').format.font={name:'Arial',size:10,color:'#4B5563'};
summary.getRange('A5:Y5').values = [headers];
summary.getRange('A5:Y5').format = { fill: '#26374B', font: { name: 'Arial', bold: true, color: '#FFFFFF' }, wrapText: true, rowHeight: 42 };
summary.getRange(`A5:Y${lastSummary}`).format.columnWidth = 17;
summary.getRange(`A5:Y${lastSummary}`).format.verticalAlignment='center';
summary.getRange(`A6:Y${lastSummary}`).format.rowHeight = 26;
summary.getRange(`A5:A${lastSummary}`).format.columnWidth = 25;
summary.getRange(`C5:D${lastSummary}`).format.columnWidth = 25;
const count = data.main.length / conditionCount;
for (let i = 0; i < conditionCount; i++) {
  const row = 6 + i, first = 2 + i * count, last = first + count - 1, c = data.conditions[i];
  const range = name => `'본 요청'!${col(name)}${first}:${col(name)}${last}`;
  const mean = name => `=IF(COUNT(${range(name)})=0,"미측정",AVERAGE(${range(name)}))`;
  const tps=range('첫 시도 유효 TPS'), memory=range('GPU 전체 메모리 최대 (MiB)');
  summary.getRange(`A${row}:E${row}`).values = [[c.id,c.map,c.option,c.status,count]];
  summary.getRange(`F${row}:P${row}`).formulas = [[
    `=SUM(${range('요청 전송 (1/0)')})`, `=SUM(${range('LLM 성공 (1/0)')})`, `=E${row}-F${row}`, `=COUNT(${tps})`,
    mean('첫 시도 유효 TPS'), `=IF(COUNT(${tps})=0,"미측정",MEDIAN(${tps}))`, mean('첫 시도 유효 TTFT (s)'), mean('LLM 준비시간 (s)'), mean('샘플 구간 UE FPS'), mean('GPU 사용률 평균 (%)'),
    `=IF(COUNT(${memory})=0,"미측정",MAX(${memory}))`,
  ]];
  const medians=Object.values(c.baseline.gpu_median_by_uuid??{});
  summary.getRange(`Q${row}:Y${row}`).values = [[c.baseline.fps??null,medians.length?Math.max(...medians):null,c.baseline.gpu_memory_peak_mib??null,
    c.graphics.screenPercentage,c.graphics.maxFPS,c.graphics.qualityLevel,c.boxes,c.eligibility,c.resource_status]];
}
summary.getRange(`J6:S${lastSummary}`).format.numberFormat = '0.000';
const notes=lastSummary+2;
summary.getRange(`A${notes}`).values = [[`본 요청은 조건별 ${count}개, 총 ${data.main.length}개 계획 항목이다. NotRun은 실제 측정이 아니며 속도는 빈칸이다.`]];
summary.getRange(`A${notes+1}`).values = [['워밍업·판정·재시도는 별도 시트에 기록한다. TPS·TTFT 요약은 유효한 첫 HTTP 시도 기준이다.']];
summary.getRange(`A${notes+2}`).values = [['GPU 메모리는 장치 전체 값이다. FPS는 UE Tick 간격 기반 샘플이다. UE 단독 값은 모델 로딩 전 공통 기준이다.']];
summary.getRange(`A${notes+3}`).values = [['일반 옵션은 1080p / 100% / 60 FPS. 최대 부하는 Tower 200% / Castle 350%, 제한 해제로 별도 비교한다.']];
summary.getRange(`A${notes}:Y${notes+3}`).format.font = { name: 'Arial', size: 10, color: '#4B5563' };
summary.tables.add(`A5:Y${lastSummary}`,true,'ConditionSummary');
summary.showGridLines = false;
summary.freezePanes.freezeRows(5);
summary.tabColor = '#26374B';
// Editable charts share the existing summary formulas; preparation requests are excluded.
graphs.showGridLines = false;
graphs.tabColor = '#385D7A';
graphs.getRange('A1:N343').format.columnWidthPx = 100;
graphs.getRange('A1:Y343').format.rowHeight = 22;
graphs.getRange('A2').values = [[data.model + ' · 조건별 그래프']];
graphs.getRange('A2:N2').format.font = {name:'Arial',size:16,bold:true};
graphs.getRange('A3').formulas = [["='조건 요약'!A3"]];
graphs.getRange('A4').values = [['E0: UE 미실행 / U1~U5: 상자 부하 / T: Tower / C: Castle. Stress는 렌더 비율·FPS 제한이 다른 최대 부하 조건.']];
graphs.getRange('A5').values = [['본 요청의 조건별 집계. 미측정은 막대·선을 생략한다. 가로축은 시간 아닌 조건 순서. GPU 메모리는 장치 전체 값.']];
graphs.getRange('A3:N5').format.font = {name:'Arial',size:10,color:'#4B5563'};
const chartSpecs = [
  ['생성 속도 중앙값 (TPS)', 'K', 1, '#3274A1', '0.0'],
  ['첫 응답 지연 평균 (초)', 'L', 1, '#C47531', '0.00'],
  ['대사 준비시간 평균 (초)', 'M', 1, '#B5983C', '0.00'],
  ['UE FPS 평균', 'N', 1, '#31877B', '0.0'],
  ['GPU 사용률 평균 (%)', 'O', 1, '#7866A1', '0.0'],
  ['GPU 메모리 최대 (GiB, 장치 전체)', 'P', 1024, '#5D7185', '0.00'],
];
graphs.getRange('R5:Y5').values = [['조건',...chartSpecs.map(s=>s[0]),'진행 상태']];
graphs.getRange('R5:Y5').format = {fill:'#26374B',font:{name:'Arial',size:10,bold:true,color:'#FFFFFF'},wrapText:true,rowHeight:42};
graphs.getRange(`R6:Y${lastSummary}`).format.font = {name:'Arial',size:10};
graphs.getRange(`R5:Y${lastSummary}`).format.columnWidth = 24;
for(let i=0;i<conditionCount;i++) {
  const row=6+i, id=data.conditions[i].id;
  const label=id.replace('L_TOWER_','T-').replace('L_CASTLE_','C-').replace('MEDIUM','MED');
  graphs.getRange(`R${row}`).values=[[label]];
  graphs.getRange(`S${row}:X${row}`).formulas=[chartSpecs.map(([,c,divisor])=>
    `=IF(ISNUMBER('조건 요약'!${c}${row}),'조건 요약'!${c}${row}/${divisor},"")`)];
  graphs.getRange(`Y${row}`).formulas=[[`='조건 요약'!D${row}`]];
}
graphs.getRange(`AA5:AF5`).values=[chartSpecs.map(s=>s[0]+' (미측정 #N/A)')];
for(let r=6;r<=lastSummary;r++) graphs.getRange(`AA${r}:AF${r}`).formulas=[chartSpecs.map((_,i)=>`=IF(ISNUMBER(${column(18+i)}${r}),${column(18+i)}${r},NA())`)];
const createdCharts=[];
const plots=['bar','line'].flatMap(type=>chartSpecs.map((spec,index)=>({type,spec,index})));
for(let i=0;i<plots.length;i++) {
  const {type,spec,index}=plots[i];
  const [title,,,color,format]=spec, c=column((type==='line'?26:18)+index);
  graphs.getRange(`${c}6:${c}${lastSummary}`).format.numberFormat=format;
  const chart=graphs.charts.add(type,[graphs.getRange(`R5:R${lastSummary}`),graphs.getRange(`${c}5:${c}${lastSummary}`)]);
  createdCharts.push(chart);
  if(type==='bar') chart.barOptions.direction='column';
  chart.title=title+(type==='line'?' · 조건 순서 추이':'');
  chart.titleTextStyle.fontSize=16;
  chart.titleTextStyle.typeface='Arial';
  chart.hasLegend=false;
  chart.xAxis={axisType:'textAxis',textStyle:{typeface:'Arial',fontSize:12}};
  chart.yAxis={numberFormatCode:format,numberFormatSourceLinked:false,textStyle:{typeface:'Arial',fontSize:12}};
  chart.series.items[0].fill=color;
  if(type==='line') chart.series.items[0].line={fill:color,style:'solid',width:2};
  chart.setPosition(`A${7+i*28}`,`O${33+i*28}`);
}
let liveChartFormulaVerified=false;
if(preview==='--charts-preview' || preview==='--lines-preview') {
  const source=main.getRangeByIndexes(1,field('첫 시도 유효 TTFT (s)'),1,1);
  const original=source.values[0][0], before=graphs.getRange('T6').values[0][0];
  if(typeof original==='number' && typeof before==='number') {
    try {
      source.values=[[original+count]];
      if(Math.abs(graphs.getRange('T6').values[0][0]-before-1)>1e-9) throw new Error('Chart formulas did not update');
      liveChartFormulaVerified=true;
    } finally {source.values=[[original]];}
  }
}
wb.recalculate();
const graphValues=graphs.getRange(`S6:X${lastSummary}`).values;
for(let i=0;i<conditionCount;i++) for(let j=0;j<chartSpecs.length;j++) {
  const [,c,divisor]=chartSpecs[j], value=summary.getRange(`${c}${6+i}`).values[0][0];
  const expected=typeof value==='number'?value/divisor:'';
  if(graphValues[i][j]!==expected) throw new Error(`Chart data mismatch ${i}/${j}`);
}
const results = summary.getRange(`E6:I${lastSummary}`).values;
for (let i = 0; i < conditionCount; i++) {
  const values = data.main.slice(i*count, (i+1)*count);
  const expected = [count, values.filter(r=>r[field('요청 전송 (1/0)')]).length, values.filter(r=>r[field('LLM 성공 (1/0)')]).length, values.filter(r=>!r[field('요청 전송 (1/0)')]).length, values.filter(r=>typeof r[field('첫 시도 유효 TPS')]==='number').length];
  if (JSON.stringify(results[i]) !== JSON.stringify(expected)) throw new Error('Summary count mismatch: '+JSON.stringify({i,actual:results[i],expected}));
}
const inspection = await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#NUM!|#NULL!',options:{useRegex:true,maxResults:20},maxChars:2000});
if (/"(?:value|text)":"#(?:REF!|DIV\/0!|VALUE!|NAME\?|NUM!|NULL!)/.test(inspection.ndjson)) throw new Error(inspection.ndjson);
await fs.writeFile(output + '.verification.json', JSON.stringify({summary_counts:results, main_rows:data.main.length, preparation_rows:data.preparation.length, formula_scan:inspection.ndjson,chart_count:plots.length,live_chart_formula_verified:liveChartFormulaVerified,chart_values:graphValues,chart_bindings:createdCharts.map(c=>({title:c.title.text,series:c.series.items.map(s=>({formula:s.formula,categoryFormula:s.categoryFormula}))}))},null,2));
if(['--charts-preview','--lines-preview','--preview'].includes(preview)) {
  for(let i=preview==='--lines-preview'?6:0;i<plots.length;i++) {
    const view=await wb.render({sheetName:graphs.name,range:`A${7+i*28}:O${33+i*28}`,scale:1,format:'png'});
    await fs.writeFile(path.join(path.dirname(output),`preview-graph-${i+1}.png`),new Uint8Array(await view.arrayBuffer()));
  }
}
if (preview === '--preview') {
  for (const sheet of [summary, main, prep, attempts, settings]) {
    const view = await wb.render({sheetName:sheet.name,range:sheet===summary?`A1:L${notes+3}`:sheet===settings?'A1:B15':'A1:M8',scale:1,format:'png'});
    await fs.writeFile(path.join(path.dirname(output), 'preview-' + sheet.name + '.png'), new Uint8Array(await view.arrayBuffer()));
  }
  const detail = await wb.render({sheetName:settings.name,range:'A27:B35',scale:1,format:'png'});
  await fs.writeFile(path.join(path.dirname(output), 'preview-실행 조건 상세.png'), new Uint8Array(await detail.arrayBuffer()));
  const options = await wb.render({sheetName:summary.name,range:`M5:Y${lastSummary}`,scale:1,format:'png'});
  await fs.writeFile(path.join(path.dirname(output), 'preview-옵션 설정 및 기준.png'), new Uint8Array(await options.arrayBuffer()));
  for(let first=1;first<=computerRows.length+1;first+=24) {
    const view=await wb.render({sheetName:computer.name,range:`A${first}:E${Math.min(first+23,computerRows.length+1)}`,scale:1,format:'png'});
    await fs.writeFile(path.join(path.dirname(output),`preview-PC 정보-${first}.png`),new Uint8Array(await view.arrayBuffer()));
  }
}
const file = await SpreadsheetFile.exportXlsx(wb);
const temporary = output + '.tmp.xlsx';
await file.save(temporary);
await fs.rename(temporary, output);
console.log(JSON.stringify({output,main_rows:data.main.length,preparation_rows:data.preparation.length}));
