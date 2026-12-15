"""Batch Furnace: turn pictures into 3D models (GLB) with AssetFurnace, unattended.

Runs on AssetFurnace's own Python (its .venv) and drives the AssetFurnace studio the same
way the studio's Create button does, through AssetFurnace's own remote control
(image_to_3dlab.mcp_server). One picture at a time, because the studio runs one at a time.

    Batch Furnace (desktop shortcut) / BatchFurnace.bat    the app
    python batch_furnace.py --cli IN OUT                    the same work without a window
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import queue
import shutil
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

FURNACE = Path(os.environ.get("ASSETFURNACE_HOME", str(Path.home() / "image-to-3dlab")))
APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = APP_DIR / "settings.json"
ICON_FILE = APP_DIR / "batch_furnace.ico"
PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
DEFAULT_MINUTES = 10          # first guess per picture, before any has finished
MAX_MINUTES_PER_PICTURE = 90  # a run with no end in sight is cancelled and marked failed
WATCH_EVERY_SECONDS = 30
STUDIO_RETRIES = 5            # how many times to wait for a studio that stopped answering
STUDIO_OPEN_SECONDS = 300     # how long a cold AssetFurnace studio gets to open

_base = Path.home() / "Documents" / "Batch Furnace"   # first-run suggestion; each user can change it
DEFAULT_PICTURES = _base / "Pictures"
DEFAULT_GLBS = _base / "3D Models"

# id: (what the app shows, AssetFurnace "want", last step or None for all)
KINDS = {
    "prop": ("Object", "prop", "finished"),
    "character": ("Character", "character", "finished"),
    "character_moves": ("Character that moves", "character", None),
}
KIND_HINTS = {
    "prop": "Things: a barrel, a sword, a tree, a house.",
    "character": "A person or creature, standing still.",
    "character_moves": "A person or creature with a skeleton and a walk. Takes longer.",
}
DETAILS = {"light": "Smaller file", "game": "Normal", "more": "More detail"}
STEP_WORDS = {
    "picture": "drawing the picture", "back": "drawing the back", "model": "making the 3D shape",
    "finished": "cleaning up and painting", "split": "splitting", "rigged": "adding a skeleton",
    "animated": "adding a move", "starting": "starting",
}
STATUS_WORDS = {"waiting": "Waiting", "working": "Working", "done": "Done", "failed": "Didn't work",
                "skipped": "Already made", "removed": "Skipped"}


def furnace():
    """AssetFurnace's remote control, imported when needed so a missing install is a clear message."""
    if str(FURNACE) not in sys.path:
        sys.path.insert(0, str(FURNACE))
    from image_to_3dlab import mcp_server
    return mcp_server


def studio_alive(studio) -> bool:
    """True if the AssetFurnace studio answers. Never starts it (unlike the studio's own calls)."""
    try:
        return studio.http.get(f"{studio.base}/api/catalog", timeout=5).status_code == 200
    except Exception:
        return False


def setup_check() -> list[tuple[bool | None, str]]:
    """Is the free 3D model ready? Read-only: never starts the studio, never downloads.
    Returns lines of (True = good, False = missing, None = can't tell yet, text)."""
    if not (FURNACE / "image_to_3dlab").is_dir():
        return [(False, f"AssetFurnace not found in {FURNACE}")]
    lines: list[tuple[bool | None, str]] = [(True, f"AssetFurnace found in {FURNACE}")]
    try:
        af = furnace()
        studio = af.Studio(start=lambda: None)
    except Exception as e:
        return lines + [(False, f"AssetFurnace couldn't be loaded ({e.__class__.__name__})")]
    if not studio_alive(studio):
        return lines + [(None, "The studio is closed, so the 3D model can't be checked. "
                               "Press Open Setup & Status to start it.")]
    lines.append((True, "The studio is running"))
    try:
        engines = af.ready_engines(studio.get("api/catalog"))
    except Exception as e:
        return lines + [(None, f"Couldn't ask the studio ({e.__class__.__name__})")]
    if engines:
        names = ", ".join(str(b.get("label") or b.get("name") or b.get("id")) for b in engines)
        lines.append((True, f"Ready to use: {names}"))
    else:
        lines.append((False, "No 3D model set up yet: install Pixal3D (step 2)"))
    return lines


# --------------------------------------------------------------------------- settings
_settings_lock = threading.Lock()


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))   # -sig: also reads Notepad-saved files
    except (OSError, ValueError):
        return {}


def update_settings(**changes) -> None:
    with _settings_lock:
        s = load_settings()
        s.update(changes)
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- keep awake
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake(on: bool) -> None:
    """Ask Windows not to sleep while this thread works (no setting is changed)."""
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


# --------------------------------------------------------------------------- the work
@dataclass
class Job:
    picture: Path
    glb_name: str
    status: str = "waiting"   # waiting | working | done | failed | skipped | removed
    step: str = ""
    seconds: float = 0.0
    error: str = ""


@dataclass
class Options:
    pictures: Path
    glbs: Path
    kind: str = "prop"
    detail: str = "game"
    watch: bool = False


def glb_names(pictures: list[Path]) -> dict[Path, str]:
    """goblin.png -> goblin.glb; if goblin.png and goblin.jpg both exist, goblin_png.glb and goblin_jpg.glb."""
    stems: dict[str, int] = {}
    for p in pictures:
        stems[p.stem.lower()] = stems.get(p.stem.lower(), 0) + 1
    return {p: (f"{p.stem}_{p.suffix[1:].lower()}.glb" if stems[p.stem.lower()] > 1 else f"{p.stem}.glb")
            for p in pictures}


def find_pictures(folder: Path, settle: float = 5) -> list[Path]:
    if not folder.is_dir():
        return []
    now = time.time()
    found = []
    for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.suffix.lower() in PICTURE_TYPES:
            try:
                if now - p.stat().st_mtime < settle:   # still being copied in
                    continue
            except OSError:
                continue
            found.append(p)
    return found


def furnace_file(made_path: str) -> Path | None:
    """A run's `made` path as a file on disk (they are kept relative to AssetFurnace's output folder)."""
    candidates = [Path(made_path), FURNACE / "output" / made_path, FURNACE / made_path]
    return next((c for c in candidates if c.is_absolute() and c.is_file()), None)


def check_picture(path: Path) -> None:
    """Fail in a second, with a clear reason, instead of inside the 3D step."""
    from PIL import Image
    try:
        with Image.open(path) as im:
            im.verify()
    except Exception:
        raise RuntimeError("not a picture it can open") from None


def short_error(e: BaseException) -> str:
    """The last line of a long error (the part that says what went wrong)."""
    lines = [ln.strip() for ln in (str(e) or e.__class__.__name__).splitlines() if ln.strip()]
    return (lines[-1] if lines else e.__class__.__name__)[:300]


class Stop(Exception):
    pass


class Batch:
    """Works through a folder. Talks to the window (or the console) through `events`."""

    def __init__(self, options: Options, events: "queue.Queue[tuple]"):
        self.af = furnace()
        self.o = options
        self.events = events
        self.jobs: dict[Path, Job] = {}
        self.removed: set[Path] = set()
        self.stop_after_current = threading.Event()
        self.stop_now = threading.Event()
        self.durations: list[float] = []
        self.started = datetime.now()
        # A client that never starts the studio itself: Batch Furnace decides when to start it,
        # so a slow-opening studio never gets a second copy started beside it.
        self.studio = self.af.Studio(start=lambda: None)
        self.log_file = self.o.glbs / "batch_furnace_log.txt"
        self.current: Job | None = None

    # -- messages out
    def say(self, text: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}"
        try:
            with self.log_file.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        self.events.put(("log", line))

    def update(self, job: Job) -> None:
        self.events.put(("job", job))

    # -- pending runs survive closing the app: the studio keeps going, and we pick it back up
    def _pending(self) -> dict:
        return load_settings().get("pending_runs", {})

    def _set_pending(self, picture: Path, run_id: str | None) -> None:
        runs = self._pending()
        if run_id:
            runs[str(picture)] = run_id
        else:
            runs.pop(str(picture), None)
        update_settings(pending_runs=runs)

    # -- studio calls that ride out a studio restart
    def call(self, fn, *args, **kwargs):
        for attempt in range(STUDIO_RETRIES):
            try:
                return fn(*args, **kwargs)
            except self.af.StudioError:
                raise
            except Exception as e:   # connection refused, timeout: the studio may be restarting
                if attempt == STUDIO_RETRIES - 1:
                    raise self.af.StudioError(f"AssetFurnace stopped answering ({e.__class__.__name__}).") from e
                self.say(f"AssetFurnace isn't answering; waiting for it ({e.__class__.__name__}).")
                if not self.wait_alive(120):
                    self.say("AssetFurnace seems to be closed; starting it again.")
                    self.open_studio()

    def wait_alive(self, seconds: float) -> bool:
        """Wait for the studio to answer, without starting another copy of it (a second copy
        would tidy up the first one's running work as if it were abandoned)."""
        end = time.time() + seconds
        while time.time() < end:
            if studio_alive(self.studio):
                return True
            self.sleep(5)
        return False

    def open_studio(self) -> None:
        """Start the studio once if it is closed, then wait (up to STUDIO_OPEN_SECONDS) until it answers."""
        if studio_alive(self.studio):
            return
        try:
            # Studio()'s public start-on-first-call: our ping just failed, so it starts exactly one copy.
            self.af.Studio().get("api/catalog")
        except self.af.StudioError:
            pass   # it gave up waiting after its own short timeout; a cold start can take longer
        if not self.wait_alive(STUDIO_OPEN_SECONDS):
            raise self.af.StudioError(f"AssetFurnace did not open within {STUDIO_OPEN_SECONDS // 60} minutes. "
                                      "Start the AssetFurnace studio yourself, then press Start again.")

    def sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if self.stop_now.is_set():
                raise Stop()
            time.sleep(0.5)

    def remove(self, picture: Path) -> None:
        """Leave a waiting picture out of this batch (the file itself is not touched)."""
        self.removed.add(picture)
        job = self.jobs.get(picture)
        if job and job.status == "waiting":
            job.status, job.step = "removed", "you skipped it"
            self.update(job)

    # -- main loop
    def scan(self) -> None:
        pictures = find_pictures(self.o.pictures)
        names = glb_names(pictures)
        for p in pictures:
            if p in self.jobs:
                continue
            job = Job(p, names[p])
            if (self.o.glbs / job.glb_name).exists():
                job.status, job.step = "skipped", "in the models folder"
            elif p in self.removed:
                job.status, job.step = "removed", "you skipped it"
            self.jobs[p] = job
            self.update(job)

    def preflight(self) -> None:
        if not studio_alive(self.studio):
            self.events.put(("status", "Opening AssetFurnace (a cold start can take a few minutes)..."))
            self.open_studio()
        catalog = self.call(self.studio.get, "api/catalog")
        if not self.af.ready_engines(catalog):
            raise self.af.StudioError("AssetFurnace has no 3D engine set up. Open the AssetFurnace studio, "
                                      "Setup & Status, and install Pixal3D (free). Press "
                                      "'Set up the free model' for the steps.")

    def run(self) -> None:
        keep_awake(True)
        try:
            self.o.glbs.mkdir(parents=True, exist_ok=True)
            self.say(f"Started. Pictures: {self.o.pictures}  Models: {self.o.glbs}  "
                     f"Kind: {KINDS[self.o.kind][0]}  Quality: {DETAILS[self.o.detail]}")
            self.events.put(("status", "Starting AssetFurnace (can take a minute)..."))
            self.preflight()
            while True:
                self.scan()   # every round, so pictures added while it works are picked up
                todo = [j for j in self.jobs.values() if j.status == "waiting"]
                if not todo:
                    if not self.o.watch:
                        break
                    self.events.put(("idle", None))
                    self.sleep(WATCH_EVERY_SECONDS)
                    continue
                self.do_one(todo[0])
                if self.stop_after_current.is_set():
                    self.say("Stopped after the current picture, as asked.")
                    break
        except Stop:
            self.say("Stopped.")
        except Exception as e:
            self.say("Couldn't go on: " + short_error(e))
            self.events.put(("fatal", short_error(e)))
            if not isinstance(e, self.af.StudioError):
                self.say(traceback.format_exc())
        finally:
            keep_awake(False)
            self.write_report()
            self.events.put(("finished", None))

    def wait_for_free_studio(self) -> None:
        """Don't queue behind something someone started in the AssetFurnace studio."""
        shown = False
        while True:
            running = (self.call(self.studio.get, "api/chains") or {}).get("running")
            if not running:
                return
            if not shown:
                self.say(f"AssetFurnace is busy with something else ({running.get('title')}); waiting for it.")
                self.events.put(("status", "AssetFurnace is busy with something else. Waiting for it to finish..."))
                shown = True
            self.sleep(20)

    def do_one(self, job: Job) -> None:
        af = self.af
        self.current = job
        job.status, job.step, job.error = "working", "starting", ""
        self.update(job)
        began = time.time()
        try:
            run_id = self._pending().get(str(job.picture))
            if run_id:
                try:
                    state = self.call(self.studio.get, f"api/chains/{run_id}")
                    if state.get("status") not in ("running", "done"):
                        run_id = None
                    else:
                        self.say(f"{job.picture.name}: picking up the run that was already going.")
                except af.StudioError:
                    run_id = None
            if not run_id:
                check_picture(job.picture)
                self.wait_for_free_studio()
                _, want, last = KINDS[self.o.kind]
                started = self.call(af.create, self.studio, want=want, image_path=str(job.picture),
                                    stop_after_step=last, finish_detail=self.o.detail,
                                    front_and_back=None, pixel_match=True)
                run_id = started["run_id"]
                self._set_pending(job.picture, run_id)
                self.say(f"{job.picture.name}: started ({', '.join(started['steps'])}).")
            run = self.follow(job, run_id, began)
            if run.get("status") != "done":
                raise af.StudioError(run.get("error") or run.get("message") or f"the run ended as {run.get('status')}")
            made = run.get("made") or {}
            src = None
            for step in ("animated", "rigged", "finished", "model"):
                src = furnace_file(made[step]) if made.get(step) else None
                if src:
                    break
            if not src:
                raise af.StudioError(f"it finished but no 3D model file was found (made: {made})")
            dest = self.o.glbs / job.glb_name
            shutil.copy2(src, dest)
            if dest.stat().st_size != src.stat().st_size:
                raise af.StudioError("the copy into the models folder came out the wrong size")
            with dest.open("rb") as f:
                if f.read(4) != b"glTF":
                    raise af.StudioError(f"{dest.name} is not a GLB file")
            self._set_pending(job.picture, None)
            job.status, job.step = "done", f"{dest.name}, {dest.stat().st_size / 1e6:.1f} MB"
            job.seconds = time.time() - began
            self.durations.append(job.seconds)
            self.say(f"{job.picture.name}: done in {job.seconds / 60:.1f} min -> {dest.name}")
        except Stop:
            job.status, job.step = "waiting", "stopped"
            job.seconds = time.time() - began
            self.update(job)
            raise
        except Exception as e:
            self._set_pending(job.picture, None)
            job.status, job.error = "failed", short_error(e)
            job.step = job.error
            job.seconds = time.time() - began
            self.say(f"{job.picture.name}: FAILED after {job.seconds / 60:.1f} min: {job.error}")
        finally:
            self.current = None
        self.update(job)

    def follow(self, job: Job, run_id: str, began: float) -> dict:
        while True:
            run = self.call(self.studio.get, f"api/chains/{run_id}")
            if run.get("status") != "running":
                return run
            if self.stop_now.is_set():
                try:
                    self.call(self.af.cancel_run, self.studio, run_id=run_id)
                except Exception:
                    pass
                self._set_pending(job.picture, None)
                self.say(f"{job.picture.name}: cancelled.")
                raise Stop()
            if time.time() - began > MAX_MINUTES_PER_PICTURE * 60:
                try:
                    self.call(self.af.cancel_run, self.studio, run_id=run_id)
                except Exception:
                    pass
                return {"status": "error",
                        "error": f"took longer than {MAX_MINUTES_PER_PICTURE} minutes, so it was cancelled"}
            current = run.get("current") or ""
            words = STEP_WORDS.get(current, current)
            pct = run.get("percent")
            job.step = f"{words} ({pct:.0f}%)" if isinstance(pct, (int, float)) and pct > 0 else words
            job.seconds = time.time() - began
            self.update(job)
            self.sleep(5)

    def minutes_left(self) -> float:
        per = (sum(self.durations) / len(self.durations) / 60) if self.durations else DEFAULT_MINUTES
        left = sum(1 for j in self.jobs.values() if j.status == "waiting") * per
        if self.current:
            left += max(per - self.current.seconds / 60, 1)
        return left

    def write_report(self) -> None:
        jobs = list(self.jobs.values())
        lines = [f"Batch Furnace report, {datetime.now():%Y-%m-%d %H:%M}",
                 f"Started {self.started:%Y-%m-%d %H:%M}.  Pictures: {self.o.pictures}",
                 f"Made as: {KINDS[self.o.kind][0]}, quality {DETAILS[self.o.detail]}", ""]
        for title, st in (("Made", "done"), ("Didn't work", "failed"), ("Not done yet", "waiting"),
                          ("Skipped by you", "removed"), ("Already made before", "skipped")):
            group = [j for j in jobs if j.status == st]
            if not group:
                continue
            lines.append(f"{title}: {len(group)}")
            for j in group:
                extra = f"  {j.seconds / 60:.1f} min" if j.seconds else ""
                why = f"  ({j.error})" if j.error else ""
                lines.append(f"  {j.picture.name} -> {j.glb_name}{extra}{why}")
            lines.append("")
        try:
            (self.o.glbs / "batch_report.txt").write_text("\n".join(lines), encoding="utf-8")
        except OSError:
            pass


# --------------------------------------------------------------------------- Windows bits
def make_icon() -> None:
    """A small furnace-flame icon, drawn once."""
    if ICON_FILE.exists():
        return
    from PIL import Image, ImageDraw
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, 248, 248), radius=56, fill=(38, 34, 46, 255))
    d.polygon([(128, 30), (196, 130), (190, 190), (128, 226), (66, 190), (60, 130), (100, 92), (104, 140)],
              fill=(255, 106, 19, 255))
    d.polygon([(128, 104), (164, 160), (158, 198), (128, 214), (98, 198), (94, 162), (116, 140)],
              fill=(255, 196, 60, 255))
    img.save(ICON_FILE, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def one_copy_only() -> bool:
    """True if no other Batch Furnace window is open (two would fight over AssetFurnace)."""
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\BatchFurnaceApp")
    return ctypes.windll.kernel32.GetLastError() != 183   # ERROR_ALREADY_EXISTS


def enable_file_drop(root, drops: "queue.Queue[tuple]") -> None:
    """Let files be dragged in from Explorer. Each drop is put on `drops` as (paths, screen_x, screen_y).

    Only a queue: calling Tk from inside this Windows message crashes Python, so the window
    picks drops up on its own timer."""
    from ctypes import wintypes
    user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
    WM_DROPFILES, GWLP_WNDPROC = 0x0233, -4
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryPoint.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.POINT)]
    shell32.DragFinish.argtypes = [ctypes.c_void_p]

    root.update_idletasks()
    hwnd = int(root.wm_frame(), 16)
    shell32.DragAcceptFiles(hwnd, True)
    old = None

    def proc(h, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                count = shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                files = []
                for i in range(count):
                    n = shell32.DragQueryFileW(wparam, i, None, 0) + 1
                    buf = ctypes.create_unicode_buffer(n)
                    shell32.DragQueryFileW(wparam, i, buf, n)
                    files.append(buf.value)
                pt = wintypes.POINT()
                shell32.DragQueryPoint(wparam, ctypes.byref(pt))
                user32.ClientToScreen(h, ctypes.byref(pt))
                shell32.DragFinish(wparam)
                drops.put((files, pt.x, pt.y))
            except Exception:
                pass
            return 0
        return user32.CallWindowProcW(old, h, msg, wparam, lparam)

    callback = WNDPROC(proc)
    old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
    root._file_drop_callback = callback   # keep it alive


# --------------------------------------------------------------------------- the window
HELP_TEXT = """How to use Batch Furnace

1.  Drag pictures into the big box (or click it to pick them).
     You can also drag in a whole folder of pictures.
2.  Pick what they are: Object, Character, or Character that moves.
3.  Press Start. You can walk away: each picture takes about 10 minutes.

When it's done, press "Open" next to "3D models go to". Every picture gets a 3D model
with the same name (goblin.png becomes goblin.glb).

Good to know
•  Your pictures are copied in; the originals are never changed or deleted.
•  Pictures that already have a model are skipped, so pressing Start again
   just carries on where it stopped.
•  You can add more pictures while it is working.
•  If a picture "Didn't work", the reason is in its row. Try a clearer
   picture: one thing, plain background, the whole thing in view.
•  Right-click a waiting picture to skip it.
•  Double-click a picture to see everything about it.
•  AssetFurnace starts by itself if it is closed. The computer stays awake
   while it works.
"""

INSTALL_LINE = "irm https://assetfurnace.com/install.ps1 | iex"
SETUP_PAGE = "viewer/setup.html"   # the studio's Setup & Status page
# (title, text, [(link text, url)], button: None / "install" / "setup")
SETUP_STEPS = [
    ("What you need",
     "A Windows 10 or 11 PC with an NVIDIA graphics card and about 10 GB of free disk space.\n"
     "It's free: no account, no API key, and nothing leaves your PC.", [], None),
    ("1.  Install AssetFurnace",
     "The free app that does the 3D work. The button opens a PowerShell window that runs\n"
     "AssetFurnace's official installer (it downloads no models yet). Press it again later to update.",
     [("AssetFurnace on GitHub", "https://github.com/Bingeljell/image-to-3dlab"),
      ("Step-by-step guide", "https://assetfurnace.com/blog/how-to-use-assetfurnace")], "install"),
    ("2.  Install the free 3D model, Pixal3D",
     "The button starts the AssetFurnace studio if it's closed and opens its Setup & Status page.\n"
     "There, click Set up next to Pixal3D (about 8 GB, free, MIT licence). It shows the size and asks first.",
     [], "setup"),
    ("3.  If setup asks for a newer graphics driver",
     "Pixal3D needs an up-to-date NVIDIA driver. Get it from NVIDIA, then try Set up again.",
     [("NVIDIA drivers", "https://www.nvidia.com/Download/index.aspx")], None),
    ("Installed AssetFurnace somewhere else?",
     "Set the ASSETFURNACE_HOME environment variable to that folder, then restart Batch Furnace.", [], None),
]


def run_installer() -> None:
    """AssetFurnace's official installer, in a PowerShell window the user can watch and answer."""
    import subprocess
    subprocess.Popen(["powershell.exe", "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                      INSTALL_LINE], creationflags=subprocess.CREATE_NEW_CONSOLE)


def open_setup_page(say=lambda text: None) -> None:
    """Start the studio once if it is closed (in its own window, like typing .\\lab), wait for it,
    then open Setup & Status in the browser. Call from a thread: a cold start takes a while."""
    import subprocess
    import webbrowser
    af = furnace()
    studio = af.Studio(start=lambda: None)
    if not studio_alive(studio):
        lab = FURNACE / "lab.cmd"
        if not lab.exists():
            raise FileNotFoundError(f"lab.cmd not found in {FURNACE}")
        say("Starting the AssetFurnace studio (a first start can take a few minutes)...")
        subprocess.Popen(["cmd.exe", "/c", str(lab)], cwd=str(FURNACE), creationflags=subprocess.CREATE_NEW_CONSOLE)
        end = time.time() + STUDIO_OPEN_SECONDS
        while not studio_alive(studio):
            if time.time() > end:
                raise TimeoutError("the studio did not open in time")
            time.sleep(3)
    say("Opening Setup & Status in your browser...")
    webbrowser.open(f"{studio.base.rstrip('/')}/{SETUP_PAGE}")

# "Quiet dark tool": neutral greys, one ember accent for the main action and the chosen option.
COLORS = {"bg": "#131117", "card": "#1c1a21", "raised": "#27242d", "hover": "#312d38", "line": "#2e2a35",
          "ink": "#ece8e1", "muted": "#a29bab", "subtle": "#6f6879", "accent": "#ff7a2a",
          "accent_hover": "#ff8f4d", "accent_off": "#4a3427", "on_accent": "#1a120c", "picked": "#24212a",
          "zone": "#18161d", "stop": "#ff7b7b", "done": "#52c48d", "working": "#7cb7ff"}
# Windows' own UI fonts (nothing bundled). First one found wins.
TEXT_FONTS = ("Segoe UI Variable Text", "Segoe UI")
SEMIBOLD_FONTS = ("Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI")
DISPLAY_FONTS = ("Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI")
MONO_FONTS = ("Cascadia Mono", "Consolas", "Courier New")
ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
ICONS = {"folder": "", "play": "", "stop": "", "help": "", "upload": "",
         "down": "", "up": ""}


def run_window(test_hook=None) -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp text on scaled screens
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Batch.Furnace")  # its own taskbar icon
    except Exception:
        pass

    if not one_copy_only():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("Batch Furnace", "Batch Furnace is already open. Look for it on the taskbar.")
        root.destroy()
        return

    try:
        make_icon()
    except Exception:
        pass

    settings = load_settings()
    C = COLORS
    root = tk.Tk()
    root.title("Batch Furnace")
    import tkinter.font as tkfont
    from PIL import Image, ImageDraw, ImageTk
    have = set(tkfont.families(root))

    def pick(names, fallback="Segoe UI"):
        return next((f for f in names if f in have), fallback)
    TEXT, SEMI, DISPLAY = pick(TEXT_FONTS), pick(SEMIBOLD_FONTS), pick(DISPLAY_FONTS)
    MONO, ICON = pick(MONO_FONTS, "Courier New"), pick(ICON_FONTS, "Segoe UI Symbol")
    SCALE = max(root.winfo_fpixels("1i") / 96.0, 1.0)   # pictures follow Windows' display scaling

    def px(n):
        return int(round(n * SCALE))

    try:   # dark title bar (Windows 10 2004+ and 11)
        root.update_idletasks()
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(root.wm_frame(), 16), 20, ctypes.byref(on), 4)
    except Exception:
        pass
    root.configure(bg=C["bg"])
    root.geometry(settings.get("window", "1520x920+30+20"))
    root.minsize(1120, 760)
    if ICON_FILE.exists():
        try:
            root.iconbitmap(default=str(ICON_FILE))
        except Exception:
            pass

    root.option_add("*Font", (TEXT, 11))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Treeview", rowheight=px(68), font=(TEXT, 11), background=C["card"],
                    fieldbackground=C["card"], bordercolor=C["card"], borderwidth=0, foreground=C["ink"])
    style.configure("Treeview.Heading", font=(SEMI, 9), background=C["card"], foreground=C["subtle"],
                    relief="flat", borderwidth=0, padding=(px(6), px(4), px(6), px(10)))
    style.map("Treeview.Heading", background=[("active", C["card"])])
    style.map("Treeview", background=[("selected", C["raised"])], foreground=[("selected", C["ink"])])
    style.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {
        "sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    style.configure("Vertical.TScrollbar", background=C["raised"], troughcolor=C["card"], bordercolor=C["card"],
                    lightcolor=C["raised"], darkcolor=C["raised"], gripcount=0, arrowsize=px(8))
    style.map("Vertical.TScrollbar", background=[("active", C["hover"])])
    root.option_add("*Menu.background", C["raised"])
    root.option_add("*Menu.foreground", C["ink"])
    root.option_add("*Menu.activeBackground", C["hover"])
    root.option_add("*Menu.activeForeground", C["ink"])
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])   # no border box

    pictures_dir = tk.StringVar(value=settings.get("pictures") or str(DEFAULT_PICTURES))
    glbs_dir = tk.StringVar(value=settings.get("glbs") or str(DEFAULT_GLBS))
    kind_var = tk.StringVar(value=settings.get("kind", "prop") if settings.get("kind") in KINDS else "prop")
    detail_var = tk.StringVar(value=settings.get("detail", "game") if settings.get("detail") in DETAILS else "game")
    watch_var = tk.BooleanVar(value=settings.get("watch", False))
    status_var = tk.StringVar()
    counts_var = tk.StringVar()

    state: dict = {"batch": None, "thread": None, "rows": {}, "thumbs": {}, "jobs": {}}
    events: "queue.Queue[tuple]" = queue.Queue()
    drops: "queue.Queue[tuple]" = queue.Queue()
    pictures: dict = {}   # drawn shapes, kept alive for Tk

    # ---- drawn shapes: smooth (anti-aliased) rounded corners, which plain Tk widgets can't do
    def shape(kind, w, h, fill, bg, outline=None, line=1.0, radius=8):
        key = (kind, w, h, fill, bg, outline, line, radius)
        if key not in pictures:
            s = 4
            im = Image.new("RGB", (w * s, h * s), bg)
            d = ImageDraw.Draw(im)
            width = max(int(line * SCALE * s), 1) if outline else 0
            box = (0, 0, w * s - 1, h * s - 1)
            if kind == "circle":
                d.ellipse(box, fill=fill, outline=outline, width=width)
            else:
                d.rounded_rectangle(box, radius=px(radius) * s, fill=fill, outline=outline, width=width)
            pictures[key] = ImageTk.PhotoImage(im.resize((w, h), Image.LANCZOS))
        return pictures[key]

    def toggle_mark(kind, on, bg):
        """Radio dot or check box, drawn so they are big and crisp."""
        key = ("mark", kind, on, bg)
        if key not in pictures:
            size, s = px(20), 4
            im = Image.new("RGB", (size * s, size * s), bg)
            d = ImageDraw.Draw(im)
            box = (s, s, size * s - s - 1, size * s - s - 1)
            ring = C["accent"] if on else C["subtle"]
            if kind == "radio":
                d.ellipse(box, outline=ring, width=int(2 * SCALE * s))
                if on:
                    m = size * s * 0.30
                    d.ellipse((m, m, size * s - m - 1, size * s - m - 1), fill=C["accent"])
            else:
                if on:
                    d.rounded_rectangle(box, radius=px(5) * s, fill=C["accent"])
                    pts = [(0.28, 0.52), (0.44, 0.68), (0.74, 0.36)]
                    d.line([(x * size * s, y * size * s) for x, y in pts], fill=C["on_accent"],
                           width=int(2.4 * SCALE * s), joint="curve")
                else:
                    d.rounded_rectangle(box, radius=px(5) * s, outline=ring, width=int(2 * SCALE * s))
            pictures[key] = ImageTk.PhotoImage(im.resize((size, size), Image.LANCZOS))
        return pictures[key]

    def label(parent, text, size=11, weight="text", color=None, bg=None, **kw):
        family = {"text": TEXT, "semi": SEMI, "display": DISPLAY, "mono": MONO}[weight]
        return tk.Label(parent, text=text, font=(family, size), fg=color or C["ink"], bg=bg or parent["bg"], **kw)

    class Button(tk.Label):
        """One button system: primary (ember), secondary (grey), danger (grey, red text), ghost (no fill).
        Same height per size, rounded corners, hover and disabled looks."""
        LOOKS = {   # fill, hover, text, disabled fill, disabled text
            "primary": ("accent", "accent_hover", "on_accent", "accent_off", "subtle"),
            "secondary": ("raised", "hover", "ink", "raised", "subtle"),
            "danger": ("raised", "hover", "stop", "raised", "subtle"),
            "ghost": (None, "raised", "muted", None, "subtle"),
        }

        def __init__(self, parent, text, command, look="secondary", size=10, height=36, padx=16, icon=None,
                     min_width=0):
            self.parent_bg = parent["bg"]
            self.look, self.command, self.enabled, self.hovered = look, command, True, False
            self.h, self.padx, self.min_width, self.icon = px(height), px(padx), px(min_width), icon
            self.font = (SEMI if look == "primary" or size >= 12 else TEXT, size)
            super().__init__(parent, bd=0, highlightthickness=0, padx=0, pady=0, compound="center", cursor="hand2",
                             font=self.font, bg=self.parent_bg)
            self.set_text(text)
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            self.bind("<ButtonRelease-1>", self._click)

        def set_text(self, text):
            self.text = f"{self.icon}   {text}" if self.icon else text
            measure = tkfont.Font(root=root, font=self.font).measure(self.text)
            if self.icon:   # the icon glyph is measured in the text font; give it its real room
                measure += px(4)
            self.w = max(measure + 2 * self.padx, self.min_width)
            self.paint()

        def paint(self):
            fill, hover, ink, off_fill, off_ink = self.LOOKS[self.look]
            if not self.enabled:
                fill, ink = off_fill, off_ink
            elif self.hovered:
                fill = hover
            color = C[fill] if fill else self.parent_bg
            img = shape("round", self.w, self.h, color, self.parent_bg, radius=7)
            self.config(image=img, text=self.text, fg=C[ink], width=self.w, height=self.h,
                        cursor="hand2" if self.enabled else "arrow")

        def _hover(self, on):
            self.hovered = on
            self.paint()

        def _click(self, event):
            if self.enabled and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
                self.command()

        def set_enabled(self, on):
            self.enabled = on
            self.paint()

    def card(parent, title=None, number=None, **pack):
        """A panel one shade lighter than the window, with a hairline edge and a numbered heading."""
        outer = tk.Frame(parent, bg=C["card"], highlightthickness=1, highlightbackground=C["line"])
        outer.pack(fill="x", **pack)
        inner = tk.Frame(outer, bg=C["card"])
        inner.pack(fill="both", expand=True, padx=px(24), pady=px(20))
        if title:
            head = tk.Frame(inner, bg=C["card"])
            head.pack(fill="x", pady=(0, px(16)))
            if number:
                tk.Label(head, image=shape("circle", px(24), px(24), C["accent"], C["card"]), text=number,
                         compound="center", font=(SEMI, 10), fg=C["on_accent"], bg=C["card"], bd=0).pack(
                    side="left", padx=(0, px(12)))
            label(head, title, 14, "semi").pack(side="left")
        return outer, inner

    # ---- header
    header = tk.Frame(root, bg=C["bg"])
    header.pack(fill="x", padx=px(32), pady=(px(24), px(16)))
    label(header, "Batch Furnace", 20, "display").pack(side="left")
    label(header, "Pictures in, 3D models out", 11, color=C["muted"]).pack(side="left", padx=(px(16), 0),
                                                                          pady=(px(8), 0))
    Button(header, "How to use", lambda: show_help(), icon=ICONS["help"]).pack(side="right")
    Button(header, "Set up the free model", lambda: show_setup(), icon="").pack(
        side="right", padx=(0, px(10)))

    body = tk.Frame(root, bg=C["bg"])
    body.pack(fill="both", expand=True, padx=px(32), pady=(0, px(24)))
    left = tk.Frame(body, bg=C["bg"], width=px(520))
    left.pack(side="left", fill="y")
    left.pack_propagate(False)
    right = tk.Frame(body, bg=C["bg"])
    right.pack(side="left", fill="both", expand=True, padx=(px(16), 0))

    # ---- step 1: add pictures
    _, step1 = card(left, "Add pictures", "1", pady=(0, px(16)))
    zone = tk.Canvas(step1, height=px(160), bg=C["card"], highlightthickness=0, cursor="hand2")
    zone.pack(fill="x")
    zone_hot = {"on": False}

    def draw_zone(event=None):
        zone.delete("all")
        w, h = zone.winfo_width(), zone.winfo_height()
        if w < 10 or h < 10:
            return
        hot = zone_hot["on"]
        zone.create_image(0, 0, anchor="nw", image=shape(
            "round", w, h, C["picked"] if hot else C["zone"], C["card"],
            outline=C["accent"] if hot else C["line"], line=1.5, radius=10))
        zone.create_text(w / 2, h / 2 - px(34), text=ICONS["upload"], font=(ICON, 20),
                         fill=C["accent"] if hot else C["muted"])
        zone.create_text(w / 2, h / 2 + px(4), text="Drag pictures here", font=(SEMI, 13), fill=C["ink"])
        zone.create_text(w / 2, h / 2 + px(28), text="or click to choose them", font=(TEXT, 10), fill=C["muted"])
        zone.create_text(w / 2, h / 2 + px(50), text="PNG, JPG or WEBP  ·  a whole folder works too",
                         font=(TEXT, 9), fill=C["subtle"])

    def zone_hover(on):
        zone_hot["on"] = on
        draw_zone()
    zone.bind("<Configure>", draw_zone)
    zone.bind("<Enter>", lambda e: zone_hover(True))
    zone.bind("<Leave>", lambda e: zone_hover(False))

    # ---- step 2: what are they
    _, step2 = card(left, "What are they?", "2", pady=(0, px(16)))
    kind_buttons = {}

    def paint_kinds():
        for k, (box, edge, parts, dot) in kind_buttons.items():
            on = kind_var.get() == k
            bg = C["picked"] if on else C["card"]
            for w in parts:
                w.config(bg=bg)
            edge.config(bg=C["accent"] if on else bg)
            dot.config(image=toggle_mark("radio", on, bg))
            box.config(highlightbackground=C["accent_off"] if on else C["line"])

    for k, (text, _, _) in KINDS.items():
        box = tk.Frame(step2, bg=C["card"], highlightthickness=1, highlightbackground=C["line"], cursor="hand2")
        box.pack(fill="x", pady=(0, px(8)))
        edge = tk.Frame(box, bg=C["card"], width=px(3))
        edge.pack(side="left", fill="y")
        inside = tk.Frame(box, bg=C["card"], padx=px(14), pady=px(10))
        inside.pack(side="left", fill="both", expand=True)
        dot = tk.Label(inside, bg=C["card"], bd=0)
        dot.pack(side="left", padx=(0, px(14)), anchor="n", pady=(px(2), 0))
        words = tk.Frame(inside, bg=C["card"])
        words.pack(side="left", fill="x", expand=True)
        title = label(words, text, 11, "semi", bg=C["card"], anchor="w")
        title.pack(fill="x")
        hint = label(words, KIND_HINTS[k], 10, color=C["muted"], bg=C["card"], anchor="w", justify="left",
                     wraplength=px(390))
        hint.pack(fill="x", pady=(px(2), 0))
        kind_buttons[k] = (box, edge, (box, inside, words, title, hint, dot), dot)
        for w in (box, edge, inside, words, title, hint, dot):
            w.bind("<Button-1>", lambda e, k=k: (kind_var.set(k), paint_kinds()))
    paint_kinds()

    # Quality: one joined, segmented control
    quality = tk.Frame(step2, bg=C["card"])
    quality.pack(fill="x", pady=(px(8), 0))
    label(quality, "Quality", 10, color=C["muted"]).pack(side="left", padx=(0, px(14)))
    segments = tk.Frame(quality, bg=C["line"], padx=1, pady=1)
    segments.pack(side="left")
    quality_buttons = {}

    def paint_quality():
        for k, b in quality_buttons.items():
            on = detail_var.get() == k
            b.config(bg=C["accent"] if on else C["raised"], fg=C["on_accent"] if on else C["ink"],
                     font=(SEMI if on else TEXT, 10))

    for i, (k, text) in enumerate(DETAILS.items()):
        b = tk.Label(segments, text=text, cursor="hand2", padx=px(14), pady=px(6), font=(TEXT, 10))
        b.pack(side="left", padx=(0 if i == 0 else 1, 0))
        b.bind("<Button-1>", lambda e, k=k: (detail_var.set(k), paint_quality()))
        b.bind("<Enter>", lambda e, k=k, b=b: b.config(bg=C["hover"]) if detail_var.get() != k else None)
        b.bind("<Leave>", lambda e: paint_quality())
        quality_buttons[k] = b
    paint_quality()

    # ---- right column. Step 3: both folders in one box (drop a folder on a row to choose it)
    _, step3 = card(right, "Folders", "3", pady=(0, px(16)))

    def folder_row(caption, var, title, pady):
        row = tk.Frame(step3, bg=C["card"])
        row.pack(fill="x", pady=pady)
        tk.Label(row, text=ICONS["folder"], font=(ICON, 18), fg=C["muted"], bg=C["card"]).pack(
            side="left", padx=(0, px(16)))
        words = tk.Frame(row, bg=C["card"])
        words.pack(side="left", fill="x", expand=True)
        label(words, caption, 10, color=C["muted"], anchor="w").pack(fill="x")
        path = label(words, "", 10, "mono", anchor="w", justify="left", wraplength=px(600))
        path.pack(fill="x", pady=(px(2), 0))
        Button(row, "Open", lambda: open_folder(var.get()), height=32, padx=14, min_width=84).pack(side="right")
        change = Button(row, "Change", lambda: choose_folder(var, title), height=32, padx=14, min_width=84)
        change.pack(side="right", padx=(0, px(8)))
        return row, path, change

    pics_row, pics_label, pics_change = folder_row("Pictures come from", pictures_dir,
                                                   "Where are the pictures?", (0, px(14)))
    tk.Frame(step3, bg=C["line"], height=1).pack(fill="x")
    models_row, glbs_label, glbs_change = folder_row("3D models go to", glbs_dir,
                                                     "Where should the 3D models go?", (px(14), 0))

    # ---- step 4: go
    _, go = card(right, "Start", "4", pady=(0, px(16)))
    buttons = tk.Frame(go, bg=C["card"])
    buttons.pack(fill="x")
    start_btn = Button(buttons, "Start", lambda: start(), look="primary", size=12, height=44, padx=28,
                       icon=ICONS["play"], min_width=170)
    start_btn.pack(side="left")
    stop_btn = Button(buttons, "Stop", lambda: stop(), look="danger", size=11, height=44, padx=22,
                      icon=ICONS["stop"])
    stop_btn.pack(side="left", padx=px(8))
    watch = tk.Frame(buttons, bg=C["card"], cursor="hand2")
    watch.pack(side="right")
    watch_box = tk.Label(watch, bg=C["card"], bd=0)
    watch_box.pack(side="left", padx=(0, px(10)))
    watch_text = label(watch, "When done, keep waiting for more pictures", 10, color=C["ink"], bg=C["card"])
    watch_text.pack(side="left")

    def paint_watch():
        watch_box.config(image=toggle_mark("check", watch_var.get(), C["card"]))
    for w in (watch, watch_box, watch_text):
        w.bind("<Button-1>", lambda e: (watch_var.set(not watch_var.get()), paint_watch()))
    paint_watch()
    status_label = label(go, "", 12, "semi", anchor="w", justify="left", wraplength=px(820))
    status_label.config(textvariable=status_var)
    status_label.pack(fill="x", pady=(px(18), px(4)))
    counts_label = label(go, "", 10, color=C["muted"], anchor="w")
    counts_label.config(textvariable=counts_var)
    counts_label.pack(fill="x")

    list_outer, list_inner = card(right)
    list_outer.pack_configure(fill="both", expand=True)
    list_frame = tk.Frame(list_inner, bg=C["card"])
    list_frame.pack(fill="both", expand=True)
    table = ttk.Treeview(list_frame, columns=("status", "step", "time"), selectmode="browse")
    table.heading("#0", text="Picture", anchor="w")
    table.heading("status", text="Status", anchor="w")
    table.heading("step", text="What's happening", anchor="w")
    table.heading("time", text="Time", anchor="e")
    table.column("#0", width=px(360), minwidth=px(240), anchor="w")
    table.column("status", width=px(150), anchor="w", stretch=False)
    table.column("step", width=px(300), anchor="w")
    table.column("time", width=px(80), anchor="e", stretch=False)
    for tag, color in (("done", C["done"]), ("failed", C["stop"]), ("working", C["working"]),
                       ("skipped", C["muted"]), ("removed", C["subtle"]), ("waiting", C["ink"])):
        table.tag_configure(tag, foreground=color)
    scroll = ttk.Scrollbar(list_frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    table.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y", padx=(px(8), 0))

    menu = tk.Menu(root, tearoff=0, font=(TEXT, 10), bd=0)
    menu.add_command(label="Skip this picture", command=lambda: skip_selected())
    menu.add_command(label="Show the pictures folder", command=lambda: open_folder(pictures_dir.get()))

    def on_right_click(event):
        row = table.identify_row(event.y)
        if row:
            table.selection_set(row)
            menu.tk_popup(event.x_root, event.y_root)
    table.bind("<Button-3>", on_right_click)

    def on_double_click(event):
        row = table.identify_row(event.y)
        picture = next((p for p, r in state["rows"].items() if r == row), None)
        job = state["jobs"].get(picture)
        if job:
            messagebox.showinfo(job.picture.name,
                                f"{STATUS_WORDS.get(job.status, job.status)}\n\n{job.error or job.step}\n\n"
                                f"Picture: {job.picture}\nModel: {Path(glbs_dir.get()) / job.glb_name}")
    table.bind("<Double-1>", on_double_click)

    # ---- details (log), folded away under the list
    details_open = tk.BooleanVar(value=False)
    holder = tk.Frame(list_inner, bg=C["card"])
    holder.pack(side="bottom", fill="x", before=list_frame)
    tk.Frame(holder, bg=C["line"], height=1).pack(fill="x", pady=(px(12), px(8)))
    details_btn = Button(holder, "Show details", lambda: toggle_details(), look="ghost", height=28, padx=10,
                         icon=ICONS["down"])
    details_btn.pack(anchor="w")
    log = tk.Text(holder, height=8, wrap="word", state="disabled", font=(MONO, 9), bg=C["bg"], fg=C["muted"],
                  relief="flat", highlightthickness=0, padx=px(12), pady=px(10))

    def toggle_details():
        if details_open.get():
            log.pack_forget()
            details_btn.icon = ICONS["down"]
            details_btn.set_text("Show details")
        else:
            log.pack(fill="x", pady=(px(8), 0))
            details_btn.icon = ICONS["up"]
            details_btn.set_text("Hide details")
        details_open.set(not details_open.get())

    def keep_clear_of_taskbar():
        """A saved window size can reach under the taskbar (or past a smaller screen): pull it back in."""
        try:
            from ctypes import wintypes

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
            user32 = ctypes.windll.user32
            root.update_idletasks()
            hwnd = int(root.wm_frame(), 16)
            outer = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(outer))
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
            over = outer.bottom - info.rcWork.bottom
            if over > 0 and root.state() == "normal":
                root.geometry(f"{root.winfo_width()}x{max(root.winfo_height() - over, 600)}")
        except Exception:
            pass
    keep_clear_of_taskbar()

    # ---- behaviour
    def running() -> bool:
        return bool(state["thread"] and state["thread"].is_alive())

    def remember():
        update_settings(pictures=pictures_dir.get(), glbs=glbs_dir.get(), kind=kind_var.get(),
                        detail=detail_var.get(), watch=watch_var.get(), window=root.geometry())

    def short_path(p: str) -> str:
        return p if len(p) < 110 else "..." + p[-107:]

    def show_folders():
        pics_label.config(text=short_path(pictures_dir.get()))
        glbs_label.config(text=short_path(glbs_dir.get()))

    def thumb(path: Path):
        if path in state["thumbs"]:
            return state["thumbs"][path]
        img = ""
        try:
            from PIL import Image, ImageTk
            with Image.open(path) as im:
                im = im.convert("RGBA")
                im.thumbnail((56, 56))
                canvas = Image.new("RGBA", (56, 56), (255, 255, 255, 0))
                canvas.paste(im, ((56 - im.width) // 2, (56 - im.height) // 2), im)
                img = ImageTk.PhotoImage(canvas)
        except Exception:
            try:
                from PIL import Image, ImageDraw, ImageTk
                blank = Image.new("RGBA", (56, 56), (0, 0, 0, 0))
                d = ImageDraw.Draw(blank)
                d.rounded_rectangle((4, 4, 52, 52), radius=8, fill=(58, 52, 66, 255))
                d.text((24, 20), "?", fill=(155, 147, 164, 255))
                img = ImageTk.PhotoImage(blank)
            except Exception:
                img = ""
        state["thumbs"][path] = img
        return img

    def fit_name(name: str, room: int = 34) -> str:
        return name if len(name) <= room else name[:room - 13] + "…" + name[-12:]

    def show_job(job: Job):
        state["jobs"][job.picture] = job
        mins = f"{job.seconds / 60:.0f} min" if job.seconds >= 60 else (f"{job.seconds:.0f} s" if job.seconds else "")
        values = (STATUS_WORDS.get(job.status, job.status), job.step, mins)
        row = state["rows"].get(job.picture)
        if row is None or not table.exists(row):
            state["rows"][job.picture] = table.insert("", "end", text="   " + fit_name(job.picture.name),
                                                       image=thumb(job.picture), values=values, tags=(job.status,))
        else:
            table.item(row, values=values, tags=(job.status,))
            if job.status == "working":
                table.see(row)

    def preview_list():
        """Before Start: show what is in the pictures folder and what is already made."""
        if running():
            return
        for row in table.get_children():
            table.delete(row)
        state["rows"].clear()
        state["jobs"].clear()
        pics = find_pictures(Path(pictures_dir.get()), settle=0)
        names = glb_names(pics)
        for p in pics:
            job = Job(p, names[p])
            if (Path(glbs_dir.get()) / job.glb_name).exists():
                job.status, job.step = "skipped", "in the models folder"
            elif p in state.get("skipped_by_user", set()):
                job.status, job.step = "removed", "you skipped it"
            show_job(job)
        refresh_status()

    def refresh_status():
        jobs = list(state["jobs"].values())
        waiting = sum(j.status == "waiting" for j in jobs)
        done = sum(j.status == "done" for j in jobs)
        failed = sum(j.status == "failed" for j in jobs)
        already = sum(j.status == "skipped" for j in jobs)
        working = next((j for j in jobs if j.status == "working"), None)
        b = state["batch"]
        parts = []
        if done:
            parts.append(f"{done} made")
        if failed:
            parts.append(f"{failed} didn't work")
        if waiting:
            parts.append(f"{waiting} waiting")
        if already:
            parts.append(f"{already} already made")
        if running() and b and (waiting or working):
            mins = b.minutes_left()
            parts.append(f"about {int(mins // 60)} h {int(mins % 60)} min left" if mins >= 60
                         else f"about {max(int(mins), 1)} min left")
        counts_var.set("   ·   ".join(parts))
        if running():
            if working:
                status_var.set(f"Working on {working.picture.name}: {working.step}")
        elif not jobs:
            status_var.set("Add some pictures to get started.")
        elif waiting:
            status_var.set(f"Ready. Press Start to make {waiting} 3D model{'s' if waiting != 1 else ''}.")
        else:
            status_var.set("Nothing waiting. Add more pictures, or open the models folder.")

    def set_running(on: bool):
        if on:
            start_btn.set_enabled(False)
            stop_btn.set_enabled(True)
            for b in (pics_change, glbs_change):
                b.set_enabled(False)
        else:
            start_btn.set_enabled(True)
            stop_btn.set_enabled(False)
            for b in (pics_change, glbs_change):
                b.set_enabled(True)

    def choose_folder(var, title):
        if running():
            return
        chosen = filedialog.askdirectory(initialdir=var.get() if Path(var.get()).is_dir() else str(Path.home()),
                                         title=title, mustexist=False)
        if chosen:
            var.set(str(Path(chosen)))
            show_folders()
            remember()
            preview_list()

    def copy_in(files: list[Path]) -> tuple[int, int]:
        """Copy pictures into the pictures folder. Returns (copied, not pictures)."""
        target = Path(pictures_dir.get())
        target.mkdir(parents=True, exist_ok=True)
        copied = ignored = 0
        for f in files:
            if f.suffix.lower() not in PICTURE_TYPES:
                ignored += 1
                continue
            if f.parent.resolve() == target.resolve():
                continue   # already there
            dest = target / f.name
            n = 2
            while dest.exists():
                dest = target / f"{f.stem} ({n}){f.suffix}"
                n += 1
            shutil.copy2(f, dest)
            os.utime(dest, (time.time() - 60, time.time() - 60))   # counts as settled, picked up at once
            copied += 1
        return copied, ignored

    def add_paths(paths: list[str]):
        files: list[Path] = []
        for p in map(Path, paths):
            if p.is_dir():
                files += [f for f in sorted(p.iterdir()) if f.is_file() and f.suffix.lower() in PICTURE_TYPES]
            elif p.is_file():
                files.append(p)
        if not files:
            messagebox.showinfo("Batch Furnace", "No pictures found there. Use PNG, JPG or WEBP pictures.")
            return
        try:
            copied, ignored = copy_in(files)
        except OSError as e:
            messagebox.showerror("Batch Furnace", f"Couldn't copy the pictures in: {e}")
            return
        if ignored:
            messagebox.showinfo("Batch Furnace", f"{ignored} file(s) were left out because they aren't "
                                                 "PNG, JPG or WEBP pictures.")
        if running():
            status_var.set(f"Added {copied} picture(s). They'll be made after the ones already waiting.")
        else:
            preview_list()

    def on_drop(paths, x, y):
        target = root.winfo_containing(x, y)
        folders = [p for p in paths if Path(p).is_dir()]
        on_row = None
        for row, var in ((models_row, glbs_dir), (pics_row, pictures_dir)):
            if target is not None and str(target).startswith(str(row)):
                on_row = var
        if on_row is not None and len(folders) == 1 and len(paths) == 1 and not running():
            on_row.set(folders[0])
            show_folders()
            remember()
            preview_list()
            return
        add_paths(paths)

    def pick_files(event=None):
        chosen = filedialog.askopenfilenames(title="Choose pictures",
                                             filetypes=[("Pictures", "*.png *.jpg *.jpeg *.webp")])
        if chosen:
            add_paths(list(chosen))

    zone.bind("<Button-1>", pick_files)

    def skip_selected():
        sel = table.selection()
        if not sel:
            return
        picture = next((p for p, r in state["rows"].items() if r == sel[0]), None)
        job = state["jobs"].get(picture)
        if not job or job.status != "waiting":
            messagebox.showinfo("Batch Furnace", "Only pictures that are waiting can be skipped.")
            return
        state.setdefault("skipped_by_user", set()).add(picture)
        if running() and state["batch"]:
            state["batch"].remove(picture)
        else:
            job.status, job.step = "removed", "you skipped it"
            show_job(job)
            refresh_status()

    def start():
        if running():
            return
        pics, glbs = Path(pictures_dir.get()), Path(glbs_dir.get())
        if pics.resolve() == glbs.resolve():
            messagebox.showerror("Batch Furnace", "The pictures and the 3D models need different folders. "
                                                  "Press Change next to one of them.")
            return
        try:
            pics.mkdir(parents=True, exist_ok=True)
            glbs.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Batch Furnace", f"Couldn't use that folder: {e}")
            return
        preview_list()
        if not any(j.status == "waiting" for j in state["jobs"].values()) and not watch_var.get():
            messagebox.showinfo("Batch Furnace", "There are no new pictures to make. Drag some pictures in first.")
            return
        remember()
        try:
            batch = Batch(Options(pics, glbs, kind_var.get(), detail_var.get(), watch_var.get()), events)
        except Exception as e:
            messagebox.showerror("Batch Furnace", "Couldn't find AssetFurnace in\n"
                                                  f"{FURNACE}\n\n{short_error(e)}")
            return
        for p in state.get("skipped_by_user", set()):
            batch.removed.add(p)
        state["batch"] = batch
        state["thread"] = threading.Thread(target=batch.run, daemon=True)
        state["thread"].start()
        set_running(True)
        status_var.set("Starting AssetFurnace...")

    def stop():
        b = state["batch"]
        if not running() or not b:
            return
        answer = messagebox.askyesnocancel(
            "Stop?",
            "Let the picture it's working on finish first?\n\n"
            "Yes:  finish this one, then stop\n"
            "No:  stop right now (this picture is thrown away)\n"
            "Cancel:  keep going")
        if answer is None:
            return
        if answer:
            b.stop_after_current.set()
            status_var.set("Will stop when this picture is done.")
        else:
            b.stop_now.set()
            status_var.set("Stopping...")
        stop_btn.set_enabled(False)

    def open_folder(path: str):
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(str(p))

    def show_help():
        win = tk.Toplevel(root, bg=C["card"])
        win.title("How to use Batch Furnace")
        win.transient(root)
        tk.Label(win, text=HELP_TEXT, justify="left", font=(TEXT, 10), bg=C["card"], fg=C["ink"],
                 padx=px(28), pady=px(24)).pack()
        Button(win, "Got it", win.destroy, look="primary", min_width=120).pack(pady=(0, px(24)))

    setup_win = {}

    def show_setup():
        """How to get the free 3D model (AssetFurnace + Pixal3D), with a live, read-only check."""
        import webbrowser
        old = setup_win.get("win")
        if old is not None and old.winfo_exists():
            old.lift()
            return
        win = tk.Toplevel(root, bg=C["card"])
        setup_win["win"] = win
        win.title("Set up the free 3D model")
        win.transient(root)
        win.resizable(False, False)
        try:
            win.iconbitmap(str(ICON_FILE))
        except Exception:
            pass
        box = tk.Frame(win, bg=C["card"])
        box.pack(fill="both", expand=True, padx=px(32), pady=(px(26), px(24)))
        label(box, "Set up the free 3D model", 16, "display").pack(anchor="w")
        label(box, "Batch Furnace hands each picture to AssetFurnace, which makes the 3D model on your own PC.",
              10, color=C["muted"]).pack(anchor="w", pady=(px(4), px(8)))

        def link(parent, text, url):
            l = tk.Label(parent, text=text + "  ↗", font=(SEMI, 10), fg=C["accent"], bg=C["card"],
                         cursor="hand2", bd=0)
            l.bind("<Enter>", lambda e: l.config(fg=C["accent_hover"], font=(SEMI, 10, "underline")))
            l.bind("<Leave>", lambda e: l.config(fg=C["accent"], font=(SEMI, 10)))
            l.bind("<ButtonRelease-1>", lambda e: webbrowser.open(url))
            return l

        note = tk.StringVar(value="")

        def say(text):   # from any thread
            root.after(0, lambda: note.set(text))

        def install():
            installed = (FURNACE / "image_to_3dlab").is_dir()
            if installed and running():
                messagebox.showinfo("Batch Furnace", "Stop the batch first: Batch Furnace runs on AssetFurnace, "
                                    "so it can't be updated while it's working.", parent=win)
                return
            if installed:
                ok = messagebox.askyesno(
                    "Update AssetFurnace",
                    "This opens a PowerShell window that runs AssetFurnace's official installer "
                    f"({INSTALL_LINE}).\n\nBatch Furnace runs on AssetFurnace, so it closes now. "
                    "Close the AssetFurnace studio window too, then open Batch Furnace again when "
                    "the installer has finished.\n\nUpdate now?", parent=win)
            else:
                ok = messagebox.askyesno(
                    "Install AssetFurnace",
                    "This opens a PowerShell window that runs AssetFurnace's official installer "
                    f"({INSTALL_LINE}). Answer its questions in that window.\n\nInstall now?", parent=win)
            if not ok:
                return
            try:
                run_installer()
            except Exception as e:
                messagebox.showerror("Batch Furnace", f"Couldn't open PowerShell: {e}", parent=win)
                return
            if installed:
                on_close()

        def setup_page():
            setup_btn.set_enabled(False)

            def work():
                try:
                    open_setup_page(say)
                    say("Setup & Status is open in your browser. Click Set up next to Pixal3D.")
                except Exception as e:
                    say(f"Couldn't open it: {e}. Start the studio yourself (.\\lab in {FURNACE}).")
                root.after(0, lambda: setup_btn.winfo_exists() and setup_btn.set_enabled(True))
                root.after(0, lambda: win.winfo_exists() and check())
            threading.Thread(target=work, daemon=True).start()

        setup_btn = None
        for title, text, links, action in SETUP_STEPS:
            label(box, title, 12, "semi").pack(anchor="w", pady=(px(14), px(4)))
            label(box, text, 10, color=C["ink"], justify="left").pack(anchor="w")
            row = tk.Frame(box, bg=C["card"])
            if action or links:
                row.pack(anchor="w", pady=(px(8), 0))
            if action == "install":
                have = (FURNACE / "image_to_3dlab").is_dir()
                Button(row, "Update AssetFurnace" if have else "Install AssetFurnace", install,
                       look="secondary" if have else "primary", height=34, padx=16).pack(side="left", padx=(0, px(20)))
            elif action == "setup":
                setup_btn = Button(row, "Open Setup & Status", setup_page, look="primary", height=34, padx=16)
                setup_btn.pack(side="left", padx=(0, px(20)))
            for text_, url in links:
                link(row, text_, url).pack(side="left", padx=(0, px(20)))
            if action == "setup":   # shown only once there is something to say
                note_label = tk.Label(box, textvariable=note, font=(TEXT, 9), fg=C["muted"], bg=C["card"],
                                      justify="left")
                note.trace_add("write", lambda *a, l=row, n=note_label: n.pack(anchor="w", pady=(px(6), 0),
                                                                               after=l) if n.winfo_exists() else None)

        # live check
        tk.Frame(box, bg=C["line"], height=1).pack(fill="x", pady=(px(20), px(14)))
        head = tk.Frame(box, bg=C["card"])
        head.pack(fill="x")
        label(head, "Your setup", 12, "semi").pack(side="left")
        status = tk.Frame(box, bg=C["card"])
        status.pack(fill="x", pady=(px(6), 0))
        marks = {True: ("✓", C["done"]), False: ("✕", C["stop"]), None: ("•", C["muted"])}

        def show(lines):
            if not win.winfo_exists():
                return
            for w in status.winfo_children():
                w.destroy()
            for ok, text in lines:
                row = tk.Frame(status, bg=C["card"])
                row.pack(anchor="w", pady=px(2))
                mark, color = marks[ok]
                tk.Label(row, text=mark, font=(SEMI, 11), fg=color, bg=C["card"], width=2).pack(side="left")
                label(row, text, 10, color=C["ink"] if ok is not False else C["stop"]).pack(side="left")
            check_btn.set_enabled(True)

        def check():
            check_btn.set_enabled(False)
            for w in status.winfo_children():
                w.destroy()
            label(status, "Checking...", 10, color=C["muted"]).pack(anchor="w")

            def work():
                try:
                    lines = setup_check()
                except Exception as e:
                    lines = [(None, f"Couldn't check ({e.__class__.__name__})")]
                root.after(0, lambda: show(lines))
            threading.Thread(target=work, daemon=True).start()

        check_btn = Button(head, "Check again", check, look="ghost", height=28, padx=10)
        check_btn.pack(side="right")
        Button(box, "Got it", win.destroy, look="primary", min_width=120).pack(pady=(px(22), 0))
        check()

    def finished_message():
        jobs = list(state["jobs"].values())
        done = sum(j.status == "done" for j in jobs)
        failed = sum(j.status == "failed" for j in jobs)
        if done or failed:
            made = f"{done} 3D model{'s' if done != 1 else ''} made" if done else ""
            bad = f"{failed} didn't work (see the red rows)" if failed else ""
            text = "All done!  " + ", ".join(x for x in (made, bad) if x) + "."
            status_var.set(text)
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            ctypes.windll.user32.FlashWindow(int(root.wm_frame(), 16), True)
        except Exception:
            pass

    def pump():
        try:
            while True:
                on_drop(*drops.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                kind, payload = events.get_nowait()
                if kind == "job":
                    show_job(payload)
                elif kind == "log":
                    log.config(state="normal")
                    log.insert("end", payload + "\n")
                    log.see("end")
                    log.config(state="disabled")
                elif kind == "status":
                    status_var.set(payload)
                    continue
                elif kind == "idle":
                    refresh_status()
                    status_var.set("Waiting for more pictures. Drag them in any time.")
                    continue
                elif kind == "fatal":
                    messagebox.showerror("Batch Furnace", payload)
                elif kind == "finished":
                    state["thread"].join(timeout=5)
                    set_running(False)
                    refresh_status()
                    finished_message()
                    continue
                refresh_status()
        except queue.Empty:
            pass
        root.after(400, pump)

    def on_close():
        if running():
            if not messagebox.askyesno(
                    "Batch Furnace",
                    "It's still working. Close anyway?\n\nThe picture being made keeps going in AssetFurnace. "
                    "Open Batch Furnace and press Start later to carry on."):
                return
        remember()
        root.destroy()

    def first_run():
        """No settings yet (a new user): ask once where pictures and models should live."""
        use_suggested = messagebox.askyesno(
            "Welcome to Batch Furnace",
            "Where should Batch Furnace keep things?\n\n"
            f"Pictures:   {pictures_dir.get()}\n3D models:  {glbs_dir.get()}\n\n"
            "Yes:  use these folders\nNo:  choose my own folders\n\n"
            "You can change them any time with the Change buttons.")
        if not use_suggested:
            for var, title in ((pictures_dir, "Where are the pictures?"),
                               (glbs_dir, "Where should the 3D models go?")):
                chosen = filedialog.askdirectory(initialdir=str(Path.home()), title=title, mustexist=False)
                if chosen:
                    var.set(str(Path(chosen)))
            show_folders()
        remember()

    root.protocol("WM_DELETE_WINDOW", on_close)
    show_folders()
    set_running(False)
    if not SETTINGS_FILE.exists() and not test_hook:
        first_run()
    preview_list()
    try:
        enable_file_drop(root, drops)
    except Exception:
        pass   # dragging is a bonus; clicking the box still works
    pump()
    if test_hook:
        test_hook(root, locals())
    root.mainloop()


# --------------------------------------------------------------------------- no window
def run_cli(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Batch Furnace without a window.")
    p.add_argument("pictures", type=Path)
    p.add_argument("glbs", type=Path)
    p.add_argument("--kind", choices=list(KINDS), default="prop")
    p.add_argument("--detail", choices=list(DETAILS), default="game")
    p.add_argument("--watch", action="store_true")
    a = p.parse_args(argv)
    events: "queue.Queue[tuple]" = queue.Queue()
    batch = Batch(Options(a.pictures, a.glbs, a.kind, a.detail, a.watch), events)
    t = threading.Thread(target=batch.run, daemon=True)
    t.start()
    last: dict[Path, str] = {}
    while True:
        try:
            kind, payload = events.get(timeout=1)
        except queue.Empty:
            continue
        if kind in ("log", "status", "fatal"):
            print(payload, flush=True)
        elif kind == "job" and last.get(payload.picture) != payload.step.split(" (")[0]:
            last[payload.picture] = payload.step.split(" (")[0]
            print(f"  {payload.picture.name}: {payload.status} {payload.step}", flush=True)
        elif kind == "finished":
            break
    t.join()
    return 1 if any(j.status == "failed" for j in batch.jobs.values()) else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        raise SystemExit(run_cli(sys.argv[2:]))
    run_window()
