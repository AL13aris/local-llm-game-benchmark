"""Capture PC specifications once before the benchmark. Exports only use the saved snapshot."""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import pathlib
import platform
import re
import shutil
import struct
import subprocess
import sys
from datetime import datetime, timezone

HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
WINDOWS_QUERY = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$issues=New-Object 'System.Collections.Generic.List[string]'
function Read-CimFields($Class,$Fields,$Namespace='root\cimv2',$Filter='') {
    try {
        $query=@{ClassName=$Class;Namespace=$Namespace;ErrorAction='Stop'}
        if ($Filter) { $query.Filter=$Filter }
        Get-CimInstance @query | Select-Object -Property $Fields
    } catch { $issues.Add($Class+': '+$_.Exception.Message); return }
}
$computer=@(Read-CimFields 'Win32_ComputerSystem' @('Name','Manufacturer','Model','TotalPhysicalMemory'))
$os=@(Read-CimFields 'Win32_OperatingSystem' @('Caption','Version','BuildNumber','OSArchitecture','TotalVisibleMemorySize'))
$cpus=@(Read-CimFields 'Win32_Processor' @('Name','Manufacturer','NumberOfCores','NumberOfLogicalProcessors','MaxClockSpeed'))
$ram=@(Read-CimFields 'Win32_PhysicalMemory' @('Capacity','Speed','ConfiguredClockSpeed','Manufacturer','PartNumber'))
$display=@(Read-CimFields 'Win32_VideoController' @('Name','AdapterCompatibility','DriverVersion'))
[ordered]@{computer=($computer|Select-Object -First 1);os=($os|Select-Object -First 1);cpus=$cpus;memory_modules=$ram;display_adapters=$display;power_plans=@();errors=$issues.ToArray()} | ConvertTo-Json -Depth 6 -Compress
'''


def numeric(value):
    try:
        number=float(value) if value is not None else None
        return number if number is not None and math.isfinite(number) else None
    except (ValueError, TypeError): return None


def query_windows():
    executable = shutil.which('powershell.exe')
    if not executable: raise RuntimeError('Windows PowerShell unavailable')
    result = subprocess.run([executable,'-NoLogo','-NoProfile','-NonInteractive','-Command',WINDOWS_QUERY],
        capture_output=True,encoding='utf-8-sig',errors='replace',timeout=45,creationflags=HIDDEN,check=True)
    return json.loads(result.stdout.strip())


def parse_nvidia_csv(text):
    devices=[]
    for row in csv.reader(io.StringIO(text)):
        if not row: continue
        if len(row)!=6: raise ValueError('Unexpected nvidia-smi columns')
        index,name,uuid,driver,memory,pci=[v.strip() for v in row]
        devices.append(dict(index=int(index),name=name,uuid=uuid,driver_version=driver,
                            memory_total_mib=numeric(memory),pci_bus_id=pci))
    return devices


def query_nvidia():
    executable=shutil.which('nvidia-smi')
    if not executable: raise RuntimeError('nvidia-smi unavailable; dedicated VRAM was not queried')
    result=subprocess.run([executable,'--query-gpu=index,name,uuid,driver_version,memory.total,pci.bus_id','--format=csv,noheader,nounits'],
        capture_output=True,encoding='utf-8',errors='replace',timeout=10,creationflags=HIDDEN,check=True)
    return parse_nvidia_csv(result.stdout)


def query_power_plan():
    executable=shutil.which('powercfg.exe')
    if not executable: raise RuntimeError('powercfg unavailable')
    result=subprocess.run([executable,'/GETACTIVESCHEME'],capture_output=True,timeout=10,creationflags=HIDDEN,check=True)
    try: text=result.stdout.decode('utf-8-sig').strip()
    except UnicodeDecodeError: text=result.stdout.decode('oem').strip()
    match=re.search(r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}',text)
    if not match: raise ValueError('Active power scheme GUID missing')
    return dict(ElementName=text[match.end():].strip().strip('()'),InstanceID=match.group(),source='powercfg /GETACTIVESCHEME')


def collect_system_info(project_root, engine_root):
    result=dict(schema_version=1,captured_utc=datetime.now(timezone.utc).isoformat(),
        capture_scope='Before model loading and UE calibration; immutable for this batch',
        computer_name=os.environ.get('COMPUTERNAME') or platform.node(),
        python=dict(version=platform.python_version(),implementation=platform.python_implementation(),bits=struct.calcsize('P')*8),
        platform=dict(system=platform.system(),release=platform.release(),version=platform.version(),architecture=platform.machine()),
        windows={},nvidia_gpus=[],engine_version=None,storage={},errors=[])
    try:
        result['windows']=query_windows()
        result['errors'].extend(result['windows'].get('errors',[]))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        result['errors'].append('Windows specifications: '+str(error))
    try: result['nvidia_gpus']=query_nvidia()
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        result['errors'].append('NVIDIA specifications: '+str(error))
    try: result['windows']['power_plans']=[query_power_plan()]
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        result['errors'].append('Power plan: '+str(error))
    try:
        build_file=pathlib.Path(project_root)/'Config/EngineBuild.version' if (pathlib.Path(project_root)/'Config/PackagedRuntime.json').is_file() else pathlib.Path(engine_root)/'Engine/Build/Build.version'
        build=json.loads(build_file.read_text(encoding='utf-8-sig'))
        result['engine_version']='.'.join(str(build[k]) for k in ('MajorVersion','MinorVersion','PatchVersion'))
        result['engine_build']={k:build.get(k) for k in ('Changelist','CompatibleChangelist','BranchName')}
    except (OSError,ValueError,KeyError) as error: result['errors'].append('UE version: '+str(error))
    try:
        usage=shutil.disk_usage(project_root)
        result['storage']=dict(project_drive=pathlib.Path(project_root).resolve().anchor,total_bytes=usage.total,free_bytes=usage.free)
    except OSError as error: result['errors'].append('Project storage: '+str(error))
    windows=result['windows']
    result['computer_name']=(windows.get('computer') or {}).get('Name') or result['computer_name']
    identity=dict(name=result['computer_name'],cpus=[(c.get('Name'),c.get('NumberOfCores'),c.get('NumberOfLogicalProcessors')) for c in windows.get('cpus',[])],
        ram=(windows.get('computer') or {}).get('TotalPhysicalMemory'),
        gpus=[g['uuid'] for g in result['nvidia_gpus']] or [g.get('Name') for g in windows.get('display_adapters',[])])
    result['pc_id']='PC-'+hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:16]
    result['pc_id_definition']='Hash of computer name and principal hardware; may change after hardware/name changes. Not a manufacturer serial number.'
    essentials=bool(windows.get('cpus') and windows.get('os') and (windows.get('computer') or {}).get('TotalPhysicalMemory') and windows.get('display_adapters'))
    result['collection_status']='Complete' if essentials and not result['errors'] else 'Partial'
    return result


def workbook_rows(snapshot, runtime_version=None):
    """Do not query today's PC while re-exporting an old experiment."""
    if not snapshot:
        return [['기록','수집 상태','미수집',None,'이 배치에 PC 정보가 저장되지 않았음. 현재 PC 정보로 소급하지 않음.']]
    rows=[]
    def add(group,item,value,unit=None,source='배치 시작 시 수집'):
        if isinstance(value,str): value=value.strip()
        rows.append([group,item,value if value is not None else '미수집',unit,source])
    def gib(value):
        n=numeric(value)
        return n/(1024**3) if n is not None else None
    win=snapshot.get('windows',{})
    computer=win.get('computer') or {}
    operating=win.get('os') or {}
    add('기록','PC ID',snapshot.get('pc_id'))
    add('기록','컴퓨터 이름',snapshot.get('computer_name'))
    add('기록','수집 시각 (UTC)',snapshot.get('captured_utc'))
    add('기록','수집 상태',snapshot.get('collection_status'))
    for i,cpu in enumerate(win.get('cpus',[]),1):
        label=f'CPU {i}'
        for item,key,unit in [('모델','Name',None),('물리 코어','NumberOfCores','개'),('논리 프로세서','NumberOfLogicalProcessors','개'),('최대 클럭 (CIM 보고)','MaxClockSpeed','MHz')]:
            add(label,item,cpu.get(key),unit,'Win32_Processor')
    if not win.get('cpus'): add('CPU','모델',None,source='Windows CPU 조회 실패')
    modules=win.get('memory_modules',[])
    capacities=[numeric(m.get('Capacity')) for m in modules]
    installed=sum(capacities) if capacities and all(n is not None for n in capacities) else None
    add('RAM','장착 모듈 용량 합계',gib(installed),'GiB','Win32_PhysicalMemory.Capacity')
    add('RAM','OS가 보고한 물리 메모리',gib(computer.get('TotalPhysicalMemory')),'GiB','Win32_ComputerSystem.TotalPhysicalMemory')
    for gpu in snapshot.get('nvidia_gpus',[]):
        label=f'NVIDIA GPU {gpu["index"]}'
        add(label,'모델',gpu.get('name'),source='nvidia-smi')
        add(label,'VRAM 보고 총량',gpu.get('memory_total_mib'),'MiB','nvidia-smi memory.total; 프로세스 사용량과 구분')
        add(label,'드라이버 버전',gpu.get('driver_version'),source='nvidia-smi')
        add(label,'장치 UUID',gpu.get('uuid'),source='자원 샘플의 GPU UUID와 연결')
        add(label,'PCI 버스',gpu.get('pci_bus_id'),source='nvidia-smi')
    if not snapshot.get('nvidia_gpus'): add('GPU','전용 VRAM',None,source='nvidia-smi 조회 불가; Win32_VideoController.AdapterRAM으로 추정하지 않음')
    for item,key in [('운영체제','Caption'),('버전','Version'),('빌드','BuildNumber'),('아키텍처','OSArchitecture')]:
        add('Windows',item,operating.get(key),source='Win32_OperatingSystem')
    add('소프트웨어','UE 버전',snapshot.get('engine_version'),source='Engine/Build/Build.version')
    add('소프트웨어','UE Changelist',snapshot.get('engine_build',{}).get('Changelist'),source='Engine/Build/Build.version')
    add('소프트웨어','llama.cpp 버전',runtime_version,source='해당 배치의 서버 --version')
    add('소프트웨어','Python 버전',snapshot.get('python',{}).get('version'))
    add('소프트웨어','Python 아키텍처',snapshot.get('python',{}).get('bits'),'bit')
    for item,key in [('제조사','Manufacturer'),('컴퓨터 모델','Model')]:add('컴퓨터',item,computer.get(key),source='Win32_ComputerSystem')
    for i,adapter in enumerate(win.get('display_adapters',[]),1):
        add(f'디스플레이 어댑터 {i}','모델',adapter.get('Name'),source='Win32_VideoController; 내장 GPU 포함')
        add(f'디스플레이 어댑터 {i}','Windows 드라이버',adapter.get('DriverVersion'),source='Win32_VideoController')
    for i,module in enumerate(modules,1):
        add(f'RAM 모듈 {i}','용량',gib(module.get('Capacity')),'GiB','Win32_PhysicalMemory')
        add(f'RAM 모듈 {i}','설정 속도 (CIM 보고)',module.get('ConfiguredClockSpeed'),'MHz','Win32_PhysicalMemory.ConfiguredClockSpeed')
    for power in win.get('power_plans',[]):add('전원','활성 전원 관리 옵션',power.get('ElementName'),source=power.get('source','Win32_PowerPlan.IsActive'))
    if not win.get('power_plans'): add('전원','활성 전원 관리 옵션',None)
    storage=snapshot.get('storage',{})
    add('저장 장치','프로젝트 드라이브',storage.get('project_drive'))
    add('저장 장치','드라이브 전체 용량',gib(storage.get('total_bytes')),'GiB','shutil.disk_usage')
    add('저장 장치','시작 시 여유 공간',gib(storage.get('free_bytes')),'GiB','shutil.disk_usage; 실행 중 잔량과 다름')
    add('기록','PC ID 기준','컴퓨터 이름·CPU·RAM·GPU 정보로 생성. 이름이나 장치가 바뀌면 달라질 수 있음.')
    for error in snapshot.get('errors',[]):add('수집 오류','상세',error,source='누락값은 0으로 대체하지 않음')
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root',type=pathlib.Path,default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument('--engine-root',default=r'C:\Program Files\Epic Games\UE_5.7')
    parser.add_argument('--output',required=True,type=pathlib.Path)
    args=parser.parse_args()
    info=collect_system_info(args.project_root,args.engine_root)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(info,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps(dict(pc_id=info['pc_id'],status=info['collection_status'],output=str(args.output)),ensure_ascii=False))


if __name__=='__main__':main()
