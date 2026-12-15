@echo off
rem Starts Batch Furnace. The 3D engine is supplied by AssetFurnace.
if not exist "%~dp0BatchFurnace.exe" (
  echo BatchFurnace.exe was not found. Rebuild or reinstall Batch Furnace.
  pause
  exit /b 1
)
start "" "%~dp0BatchFurnace.exe"