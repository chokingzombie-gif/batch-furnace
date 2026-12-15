# Furnace Batch

Furnace Batch is a small Windows desktop app for sending a folder of pictures to AssetFurnace and collecting the resulting GLB models. It queues pictures, resumes batches, reports failures and lets you stop cleanly.

## Run it

Double-click `FurnaceBatch.exe`. It looks for AssetFurnace at `%USERPROFILE%\image-to-3dlab`. If AssetFurnace is installed elsewhere, set the `ASSETFURNACE_HOME` environment variable to its folder before starting Furnace Batch.

Furnace Batch is its own app and Git repository. The 3D generation engine remains AssetFurnace, so AssetFurnace must be installed separately. Furnace Batch does not bundle AssetFurnace's Python environment, models, or generation services.

## Use it

1. Drag pictures or a folder into the window, or click to choose them.
2. Choose Object, Character, or Character that moves.
3. Press **START**. Each picture can take several minutes.
4. Open the models folder when the batch finishes.

Original pictures are copied, not changed or deleted. Existing GLBs are skipped when you resume a batch. You can add pictures while a batch runs. The app writes a batch report and log in the models folder.

Use **Folders** in the app to choose where pictures are collected and where models are saved. Defaults are under `Documents\Furnace Batch`.

## Build the launcher

The launcher is a small Windows executable built with the .NET Framework C# compiler included with Windows:

```powershell
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /out:FurnaceBatch.exe /win32icon:furnace_batch.ico /reference:System.Windows.Forms.dll FurnaceBatchLauncher.cs
```

The launcher starts `furnace_batch.py` using AssetFurnace's own Python environment. Python dependencies and the AssetFurnace generation engine are not bundled.

## Command line

```powershell
& "$env:USERPROFILE\image-to-3dlab\.venv\Scripts\python.exe" furnace_batch.py --cli <pictures> <models> [--kind prop|character|character_moves] [--detail light|game|more] [--watch]
```

## Files

- `furnace_batch.py` — desktop app and command-line batch runner
- `FurnaceBatch.exe` — Windows launcher
- `FurnaceBatchLauncher.cs` — launcher source
- `furnace_batch.ico` — app icon
- `fonts/` — Courier Prime fonts, distributed under SIL Open Font License 1.1; see `fonts/OFL.txt`
- `settings.json` — local folders and preferences, generated per user and intentionally not tracked by Git

## License

Furnace Batch source and launcher are released under the MIT License. The bundled fonts have their own SIL Open Font License; see `fonts/OFL.txt`.