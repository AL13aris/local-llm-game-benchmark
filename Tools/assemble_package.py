"""Assemble a cooked Windows game and local helpers; never archive source code."""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import urllib.request
import zipfile
import run_all_models as base


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination',type=pathlib.Path,required=True)
    parser.add_argument('--allow-incomplete-models',action='store_true',help='Internal staging only; launcher precheck still rejects missing models')
    args=parser.parse_args()
    root=pathlib.Path(__file__).resolve().parents[1]
    dest=args.destination.resolve()
    if not dest.is_relative_to(root/'Saved/Packaged'):
        raise ValueError('Destination must be inside this project Saved/Packaged')
    game=dest/'Benchmark/Binaries/Win64/Benchmark.exe'
    if not game.is_file(): raise FileNotFoundError('Cook/stage the Development game first: '+str(game))
    for folder in ('Config','Tools','Docs'):
        shutil.copytree(root/folder,dest/folder,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copy2(root/'Benchmark.uproject',dest/'Benchmark.uproject')
    shutil.copy2(root/'평가 합산.bat',dest/'평가 합산.bat')
    runtime=dest/'Runtime'; runtime.mkdir(exist_ok=True)
    # The embedded interpreter is independent of the user's Python installation.
    cache=root/'Saved/PackagingDownloads'; cache.mkdir(exist_ok=True)
    archive=cache/'python-3.14.3-embed-amd64.zip'
    expected='ad4961a479dedbeb7c7d113253f8db1b1935586b73c27488712beec4f2c894e6'
    if not archive.is_file():
        urllib.request.urlretrieve('https://www.python.org/ftp/python/3.14.3/'+archive.name,archive)
    if base.sha256(archive)!=expected: raise ValueError('Python official SHA-256 mismatch')
    python=runtime/'Python'; python.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as zipped:
        for name in zipped.namelist():
            if not (python/name).resolve().is_relative_to(python.resolve()): raise ValueError('Unsafe runtime path')
        zipped.extractall(python)
    (python/'python314._pth').write_text('python314.zip\n.\n../../Tools\n',encoding='utf-8')
    if not (dest/'Tools/ExcelVendor/xlsxwriter/__init__.py').is_file():
        raise FileNotFoundError('Bundled Excel writer missing from Tools/ExcelVendor')
    if (runtime/'Node/node_modules/@oai/artifact-tool').exists():
        raise ValueError('Choose a fresh package destination or move the obsolete Node runtime outside the package')
    base.save_json(dest/'Config/SpreadsheetRuntime.local.json',dict(engine='XlsxWriter',location='Tools/ExcelVendor'))
    shutil.copytree(root/'Binaries/Win64/LlamaCPP',dest/'Binaries/Win64/LlamaCPP',dirs_exist_ok=True)
    # CUDA Toolkit must not be required on a benchmark PC; only the NVIDIA driver remains external.
    cuda=pathlib.Path(r'C:/Program Files/NVIDIA GPU Computing Toolkit/CUDA/v13.1')
    llama=dest/'Binaries/Win64/LlamaCPP/CUDA'
    for name in ('cublas64_13.dll','cublasLt64_13.dll'):
        shutil.copy2(cuda/'bin/x64'/name,llama/name)
    shutil.copy2(cuda/'EULA.txt',llama/'CUDA-EULA.txt')
    crt=pathlib.Path(r'C:/Program Files/Microsoft Visual Studio/18/Community/VC/Redist/MSVC/14.44.35112/x64/Microsoft.VC143.CRT')
    for target in (game.parent,llama,python):
        for file in crt.glob('*.dll'): shutil.copy2(file,target/file.name)
    registry=base.read_json(root/'Config/BenchmarkModels.json')
    missing=[]
    for model in registry['models']:
        if not model.get('enabled',True): continue
        source=base.inside(root,model['relativePath']); target=base.inside(dest,model['relativePath'])
        if not source.is_file() and args.allow_incomplete_models:
            missing.append(model['id'])
            continue
        if source.stat().st_size!=model['sizeBytes']: raise ValueError('Incomplete model: '+str(source))
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            # Same-volume hard links conserve disk; copying this whole package elsewhere yields full files.
            try: os.link(source,target)
            except OSError: shutil.copy2(source,target)
    shutil.copy2(pathlib.Path(r'C:/Program Files/Epic Games/UE_5.7/Engine/Build/Build.version'),dest/'Config/EngineBuild.version')
    base.save_json(dest/'Config/PackagedRuntime.json',dict(gameExecutable='Benchmark/Binaries/Win64/Benchmark.exe'))
    compiler=r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    subprocess.run([compiler,'/nologo','/target:winexe','/reference:System.Windows.Forms.dll','/reference:System.Drawing.dll','/reference:System.Web.Extensions.dll',
        '/out:'+str(dest/'실험 시작.exe'),str(root/'Tools/RunExperiments.cs')],check=True)
    manifest=dict(created_utc=base.utc(),root=str(dest),game_sha256=base.sha256(game),python_sha256=expected,
        selected_models=[m['id'] for m in registry['models'] if m.get('enabled',True)],measured_experiment_started=False,
        launch='실험 시작.exe',readme='README.md',models_complete=not missing,missing_models=missing,
        note='Keep this entire folder together. Models are same-volume hard links to verified source files.')
    landscape=base.read_json(root/'Config/BenchmarkMatrix.json')['landscape']
    manifest['landscape_loading_skip']=dict(enabled=True,
        load_timeout_seconds=landscape.get('loadTimeoutSeconds',120),
        single_device_vram_pressure_ratio=landscape.get('vramPressureRatio',.98),
        sustained_pressure_seconds=landscape.get('vramPressureSeconds',5),
        explicit_ue_memory_error=True,unmeasured_values='blank',preflight_skip_scope='all_models_same_condition')
    manifest.update(excel_engine='XlsxWriter', measurement_exports_excel=False,
                    model_file_check='SizeAndGGUFHeaderOnly', model_selection_ui=True)
    base.save_json(dest/'package_manifest.json',manifest)
    shutil.copy2(root/'README.md',dest/'README.md')
    legacy_readme=dest/'먼저 읽기.txt'
    if legacy_readme.is_file():legacy_readme.unlink()
    print(json.dumps(manifest,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
