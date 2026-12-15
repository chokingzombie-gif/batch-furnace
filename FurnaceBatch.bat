@echo off
rem Starts Furnace Batch. The 3D engine is supplied by AssetFurnace.
if not exist "%~dp0FurnaceBatch.exe" (
  echo FurnaceBatch.exe was not found. Rebuild or reinstall Furnace Batch.
  pause
  exit /b 1
)
start "" "%~dp0FurnaceBatch.exe"