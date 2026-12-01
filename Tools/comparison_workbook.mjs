import fs from 'node:fs/promises';
import path from 'node:path';

export async function buildComparison({Workbook,SpreadsheetFile,data,output,preview}) {
  const wb=Workbook.create(), source=wb.worksheets.add('모델 비교'), graphs=wb.worksheets.add('그래프');
  const computer=wb.worksheets.add('PC 정보'), pcRows=data.system_info_rows??[];
  computer.getRange(`A1:E${pcRows.length+1}`).values=[['구분','항목','값','단위','출처 및 설명'],...pcRows];
  computer.getRange(`A1:E${pcRows.length+1}`).format.font={name:'Arial',size:10};
  computer.getRange(`A1:E${pcRows.length+1}`).format.columnWidth=28;
  computer.getRange(`C1:C${pcRows.length+1}`).format.columnWidth=62;
  computer.getRange(`E1:E${pcRows.length+1}`).format.columnWidth=70;
  computer.getRange(`A1:E${pcRows.length+1}`).format.rowHeight=28;
  computer.getRange('A1:E1').format={fill:'#26374B',font:{name:'Arial',bold:true,color:'#FFFFFF'}};
  computer.getRange(`B1:B${pcRows.length+1}`).format.columnWidth=30;
  computer.getRange(`D1:D${pcRows.length+1}`).format.columnWidth=10;
  computer.getRange(`C2:E${Math.max(2,pcRows.length+1)}`).format.wrapText=true;
  for(let i=0;i<pcRows.length;i++) computer.getRange(`A${i+2}:E${i+2}`).format.rowHeight=Math.max(28,Math.ceil(Math.max(String(pcRows[i][2]??'').length/60,String(pcRows[i][4]??'').length/68))*14+12);
  for(let i=0;i<pcRows.length;i++) {
    if(pcRows[i][1]==='수집 시각 (UTC)') computer.getRange(`C${i+2}`).format.numberFormat='yyyy-mm-dd hh:mm:ss.000';
    else if(typeof pcRows[i][2]==='number') computer.getRange(`C${i+2}`).format.numberFormat=pcRows[i][3]==='GiB'?'0.00':'#,##0';
  }
  computer.showGridLines=false;computer.freezePanes.freezeRows(1);
  const metrics=['TPS 중앙값','TTFT 평균 (초)','대사 준비시간 평균 (초)','UE FPS 평균','GPU 사용률 평균 (%)','GPU 메모리 최대 (GiB)'];
  const palette=['#0072B2','#E69F00','#009E73','#CC79A7','#D55E00','#56B4E9','#8B4513','#6A3D9A','#1B7837','#B2182B','#666666','#A6761D','#E7298A','#00441B','#253494'];
  const col=n=>{let s='';for(n++;n;n=Math.floor((n-1)/26))s=String.fromCharCode(65+(n-1)%26)+s;return s;};
  source.getRange('A1:K1').values=[['모델','조건',...metrics,'진행 상태','모델별 결과 파일','PC ID']];
  let row=2;
  for(const m of data.models) for(let i=0;i<data.conditions.length;i++) {
    source.getRange(`A${row}:K${row}`).values=[[m.label,data.conditions[i],...m.metrics[i],m.statuses[i],m.file,data.pc_id]];
    row++;
  }
  source.getRange(`A1:K${row-1}`).format.font={name:'Arial',size:10};
  source.getRange(`A1:K${row-1}`).format.columnWidth=24;
  source.getRange(`A1:B${row-1}`).format.columnWidth=32;
  source.getRange(`J1:J${row-1}`).format.columnWidth=90;
  source.getRange('A1:K1').format={fill:'#26374B',font:{name:'Arial',size:10,bold:true,color:'#FFFFFF'},wrapText:true,rowHeight:36};
  source.getRange(`C2:H${row-1}`).format.numberFormat='0.000';
  source.tables.add(`A1:K${row-1}`,true,'AllModelSummary');
  source.freezePanes.freezeRows(1);source.showGridLines=false;
  graphs.showGridLines=false;
  graphs.getRange('A1:O225').format.columnWidthPx=100;
  graphs.getRange('A1:O225').format.rowHeight=22;
  graphs.getRange('A2').values=[['전체 모델 조건별 비교']];
  graphs.getRange('A2:O2').format.font={name:'Arial',size:16,bold:true};
  graphs.getRange('A3').values=[[data.fixture?'검증용 가상 지표 — 실제 모델 성능 아님':data.development?'개발 확인 실행': '본측정 실행']];
  graphs.getRange('A4').values=[[`PC ID: ${data.pc_id??'미수집'} / 배치: ${data.batch_id}`]];
  graphs.getRange('A5').values=[['가로축은 조건 순서이며 시간 추이가 아니다. T=Tower, C=Castle. 미측정 구간은 선을 잇지 않는다.']];
  graphs.getRange('A3:O5').format.font={name:'Arial',size:10,color:'#4B5563'};
  for(let metric=0;metric<6;metric++) {
    const first=6+metric*22, last=first+data.conditions.length-1;
    graphs.getRange(`R${first-1}:${col(18+data.models.length-1)}${first-1}`).values=[['조건',...data.models.map(m=>m.label)]];
    for(let i=0;i<data.conditions.length;i++) {
      const id=data.conditions[i].replace('L_TOWER_','T-').replace('L_CASTLE_','C-').replace('MEDIUM','MED');
      graphs.getRange(`R${first+i}`).values=[[id]];
      for(let j=0;j<data.models.length;j++) {
        const ref=`'모델 비교'!${col(2+metric)}${2+j*data.conditions.length+i}`;
        // #N/A makes Excel preserve a gap even after recalculating a formula.
        graphs.getRange(`${col(18+j)}${first+i}`).formulas=[[`=IF(COUNT(${ref})=0,NA(),${ref})`]];
      }
    }
    const ranges=[graphs.getRange(`R${first-1}:R${last}`),...data.models.map((_,j)=>graphs.getRange(`${col(18+j)}${first-1}:${col(18+j)}${last}`))];
    const chart=graphs.charts.add('line',ranges);
    chart.title=metrics[metric];chart.titleTextStyle.fontSize=16;chart.titleTextStyle.typeface='Arial';
    chart.legend={position:'top',textStyle:{typeface:'Arial',fontSize:11}};
    chart.xAxis={axisType:'textAxis',textStyle:{typeface:'Arial',fontSize:12}};
    chart.yAxis={numberFormatCode:metric===1||metric===2||metric===5?'0.00':'0.0',numberFormatSourceLinked:false,textStyle:{typeface:'Arial',fontSize:12}};
    chart.series.items.forEach((s,j)=>{s.line={fill:palette[j%palette.length],style:'solid',width:2};s.fill=palette[j%palette.length];});
    chart.setPosition(`A${7+metric*36}`,`O${41+metric*36}`);
  }
  wb.recalculate();
  // Source aggregates are imported from each saved model workbook, never from warmups.
  const expected=data.models.map(m=>m.metrics);
  await fs.writeFile(output+'.verification.json',JSON.stringify({chart_count:6,series_per_chart:data.models.length,conditions:data.conditions.length,source_metrics:expected},null,2));
  if(preview==='--preview') for(let i=0;i<6;i++) {
    const image=await wb.render({sheetName:'그래프',range:`A${7+i*36}:O${41+i*36}`,scale:1,format:'png'});
    await fs.writeFile(path.join(path.dirname(output),`preview-comparison-${i+1}.png`),new Uint8Array(await image.arrayBuffer()));
  }
  if(['--preview','--pc-preview'].includes(preview)) for(const [sheetName,range,name] of [['모델 비교','A1:I10','source'],['PC 정보','A1:E15','pc']]) {
    if(preview==='--pc-preview' && sheetName!=='PC 정보') continue;
    const image=await wb.render({sheetName,range,scale:1,format:'png'});
    await fs.writeFile(path.join(path.dirname(output),`preview-comparison-${name}.png`),new Uint8Array(await image.arrayBuffer()));
  }
  const file=await SpreadsheetFile.exportXlsx(wb);await file.save(output+'.tmp.xlsx');await fs.rename(output+'.tmp.xlsx',output);
}
