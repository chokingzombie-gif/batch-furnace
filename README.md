# Batch Furnace

Batch Furnace is a small Windows desktop app that turns a folder of pictures into 3D models (GLB files) using [AssetFurnace](https://github.com/Bingeljell/image-to-3dlab), unattended.

Drag pictures in, choose what they are, press **Start** and walk away. Each picture goes to AssetFurnace one at a time, and the finished model is saved with the same name (`goblin.png` becomes `goblin.glb`). It can resume a stopped batch, keeps going if AssetFurnace restarts, tells you why a picture failed, and can keep watching the folder for new pictures.

Batch Furnace is a separate project and isn't made by the AssetFurnace authors. It doesn't include AssetFurnace or any AI models: those are installed separately.

## What you need

| What | Notes |
|---|---|
| Windows 10 or 11 | The app uses Windows-only features (drag and drop from Explorer, keep-awake, the launcher). |
| **AssetFurnace** | Install it from [github.com/Bingeljell/image-to-3dlab](https://github.com/Bingeljell/image-to-3dlab) (Apache-2.0); see its [step-by-step guide](https://assetfurnace.com/blog/how-to-use-assetfurnace). Tested with AssetFurnace **v0.7.0**. |
| A 3D engine set up in AssetFurnace | Open the AssetFurnace studio, go to **Setup & Status**, and install **Pixal3D**. AssetFurnace downloads its own models; Batch Furnace never downloads anything. |
| A suitable GPU | Whatever AssetFurnace needs for its 3D engine. Each picture takes about 5–15 minutes. |

### Get the free 3D model

Batch Furnace doesn't use an online AI service or an API key. The 3D model runs on your own PC through AssetFurnace, for free: no account, no credits, and nothing is uploaded. On Windows that model is **Pixal3D**, and it needs an **NVIDIA** graphics card.

The app walks you through it:

- **No AssetFurnace yet?** Open `BatchFurnace.exe`. It offers to install AssetFurnace: press **Yes** and a PowerShell window runs AssetFurnace's official installer (`irm https://assetfurnace.com/install.ps1 | iex`). When it finishes, open Batch Furnace again.
- **Then press "Set up the free model"** (top right). That window has buttons for each step:
  1. **Install / Update AssetFurnace** runs the same official installer.
  2. **Open Setup & Status** starts the AssetFurnace studio if it's closed and opens its setup page. Click **Set up** next to Pixal3D (about 8 GB, MIT licence). It shows the size and asks before downloading.
  3. **NVIDIA drivers**: if Pixal3D asks for a newer driver, get one from [nvidia.com](https://www.nvidia.com/Download/index.aspx).

  At the bottom, **Your setup** shows whether AssetFurnace is found, whether the studio is running and whether Pixal3D is ready. This check only reads; it never downloads anything.

Prefer to do it by hand? Install with the line above (see [AssetFurnace on GitHub](https://github.com/Bingeljell/image-to-3dlab) and its [step-by-step guide](https://assetfurnace.com/blog/how-to-use-assetfurnace)). Then run `.\lab` in the AssetFurnace folder and install Pixal3D from **Setup & Status**.

Batch Furnace runs on **AssetFurnace's own Python environment** (its `.venv`). Python, Tkinter, Pillow and `requests` all come from there, so there is nothing else to `pip install`.

### Where Batch Furnace looks for AssetFurnace

By default: `%USERPROFILE%\image-to-3dlab`. If you installed AssetFurnace somewhere else, set the `ASSETFURNACE_HOME` environment variable to that folder before starting Batch Furnace. If the AssetFurnace studio runs on a different address than `http://127.0.0.1:8777`, set `ASSETFURNACE_URL` (an AssetFurnace setting).

## Install

```powershell
git clone https://github.com/chokingzombie-gif/batch-furnace.git
```

Or download the ZIP from GitHub and unzip it anywhere you can write to (for example `Documents\Batch Furnace App`). Don't put it in `Program Files`: the app saves its settings next to itself.

## Run it

Double-click **`BatchFurnace.exe`** (or `BatchFurnace.bat`). It starts `batch_furnace.py` with AssetFurnace's Python. If AssetFurnace isn't found, it says where it looked and offers to install it. If no 3D model is set up yet, press **Set up the free model** (see [Get the free 3D model](#get-the-free-3d-model)).

**First run:** Batch Furnace asks where to keep things. It suggests `Documents\Batch Furnace\Pictures` for pictures and `Documents\Batch Furnace\3D Models` for models; you can pick your own folders instead. Your choice is saved in `settings.json` next to the app (see `settings.example.json` for what it holds). Change the folders any time with the **Change** buttons.

Then:

1. Drag pictures or a whole folder into the window, or click the box to choose them.
2. Choose **Object**, **Character** or **Character that moves**, and a quality.
3. Press **Start**. AssetFurnace opens by itself if it's closed, and the computer stays awake while it works.
4. When it's done, press **Open** next to "3D models go to".

Good to know:

- Pictures are copied into the pictures folder; your originals are never changed or deleted.
- Pictures that already have a model are skipped, so pressing Start again carries on where it stopped.
- You can add pictures while a batch is running. Right-click a waiting picture to skip it; double-click any picture for details.
- **Stop** asks whether to finish the current picture first or stop right away.
- A `batch_report.txt` and `batch_furnace_log.txt` are written to the models folder.
- Tips for pictures that "didn't work": one thing per picture, plain background, the whole thing in view.

## Command line

The same work without a window:

```powershell
& "$env:USERPROFILE\image-to-3dlab\.venv\Scripts\python.exe" batch_furnace.py --cli <pictures-folder> <models-folder> [--kind prop|character|character_moves] [--detail light|game|more] [--watch]
```

It exits with code 1 if any picture failed.

## Build the launcher

`BatchFurnace.exe` is a tiny launcher built from `BatchFurnaceLauncher.cs` with the C# compiler that comes with Windows (.NET Framework 4):

```powershell
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /out:BatchFurnace.exe /win32icon:batch_furnace.ico /reference:System.Windows.Forms.dll BatchFurnaceLauncher.cs
```

## How it talks to AssetFurnace

Batch Furnace imports AssetFurnace's own remote-control module (`image_to_3dlab.mcp_server`) and uses its `Studio` client and the `create`, `cancel_run` and `ready_engines` functions, the same way AssetFurnace's agent tools do. It starts the studio itself when needed and never starts a second copy. It also reads finished files from AssetFurnace's `output` folder. These parts of AssetFurnace aren't a promised, stable API, so a future AssetFurnace version could need a small update here.

## Privacy

Batch Furnace only talks to the AssetFurnace studio on your own computer; it sends nothing over the internet itself (AssetFurnace has its own settings for that). The only exceptions are things you start yourself: the **Install / Update AssetFurnace** button downloads AssetFurnace's installer from assetfurnace.com, and the links open in your browser. Your folders, window size and in-progress runs are kept in `settings.json`, and logs go to your models folder. Both stay on your computer and are excluded from Git.

## Files

- `batch_furnace.py` — the app and the command-line runner
- `BatchFurnace.exe` / `BatchFurnaceLauncher.cs` — Windows launcher and its source
- `BatchFurnace.bat` — alternative launcher
- `batch_furnace.ico` — app icon
- `settings.example.json` — what `settings.json` holds (yours is created on first run)

The app uses Windows' own fonts (Segoe UI and Cascadia Mono or Consolas), so nothing extra is bundled.

## License

Batch Furnace is released under the [MIT License](LICENSE). AssetFurnace is a separate project under its own license (Apache-2.0).
