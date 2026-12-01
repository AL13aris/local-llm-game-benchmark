@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem GBNF 대조 측정: 같은 PC에서 Gemma 4 12B를 GBNF 적용(A) -> 미적용(B) 순서로 16조건씩 측정한다.
rem Calibrate A on this PC and reuse its box counts for B.
set "PY=.\Runtime\Python\python.exe"
set "MODEL=gemma4-12b-ud-q4-k-xl"
set "REF="
set "TAG=gbnf_comparison_20261124"

echo [확인] 실행 파일과 모델 파일을 확인합니다.
"%PY%" -X utf8 -u Tools\run_matrix.py --project-root "%CD%" --check --no-export --model %MODEL% --output-constraint none --ablation %TAG%
if errorlevel 1 goto fail

echo.
echo [A] GBNF 적용 - 16조건 x 100회 (본측정 클라이언트 그대로, 약 1시간)
"%PY%" -X utf8 -u Tools\run_matrix.py --project-root "%CD%" --measured --no-export --model %MODEL% --output-constraint gbnf --ablation %TAG%
if errorlevel 1 goto fail

echo.
for /f "delims=" %%I in ('powershell -NoProfile -Command "$p=Get-ChildItem -Directory Saved\BenchmarkMatrices | Sort-Object Name -Descending | Select-Object -First 1; $j=Get-Content -LiteralPath (Join-Path $p.FullName summary.json) -Raw -Encoding UTF8 | ConvertFrom-Json; if($j.status -eq 'Finished' -and $j.ablation -eq '%TAG%' -and $j.output_constraint -eq 'gbnf'){$p.FullName}"') do set "REF=%%I"
if not defined REF goto fail
echo [B] GBNF 미적용 + 생성 후 코드 검사 - 16조건 x 100회 (약 1시간)
"%PY%" -X utf8 -u Tools\run_matrix.py --project-root "%CD%" --measured --no-export --model %MODEL% --reuse-calibration "%REF%" --output-constraint none --ablation %TAG%
if errorlevel 1 goto fail

echo.
echo 완료. 원자료: Saved\BenchmarkMatrices\*_matrix_* (A) 와 *_matrix_nogbnf_* (B)
pause
exit /b 0

:fail
echo.
echo 중간에 멈췄습니다. 위 메시지와 Saved\BenchmarkMatrices 최신 폴더의 summary.md 를 확인하세요.
pause
exit /b 1
