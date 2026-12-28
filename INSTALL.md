# Install LectureCut on Windows

The desktop player requires Windows x64 and an internet connection during setup. Afterward you can match videos to PDF slides offline or edit offline with a matching word-level transcript.

## 1. Install Python and FFmpeg

Install [64-bit Python 3.11 or newer](https://www.python.org/downloads/windows/). Enable the option to add Python to PATH if prompted.

The easiest way to install FFmpeg and ffprobe is to open PowerShell and run this WinGet command.

```powershell
winget install --id Gyan.FFmpeg --exact
```

Once it finishes, open a fresh PowerShell window as described in step 2.

**If WinGet is unavailable**, download a recent [Windows build of FFmpeg](https://ffmpeg.org/download.html#build-windows), extract it, and add the `bin` folder containing `ffmpeg.exe` and `ffprobe.exe` to your user PATH. LectureCut has been tested with FFmpeg 9.1.

To add a folder to PATH, search Windows for **Edit environment variables for your account**, select **Path** under user variables, then choose **Edit → New**. Paste the full folder path and confirm with **OK**.

## 2. Open the project folder

If you downloaded LectureCut as a ZIP, extract it first. Open the folder containing `setup_player.ps1` in File Explorer. Type `powershell` in the address bar and press Enter.

Check that all three commands print a version before continuing.

```powershell
python --version
ffmpeg -version
ffprobe -version
```

If a command is missing, check its PATH entry and open a fresh PowerShell window in the same folder.

## 3. Install and launch the player

```powershell
.\setup_player.ps1
```

The script creates or reuses `.venv`, installs the Python dependencies, and verifies the libmpv download before extracting it. If you are updating an older installation, run the script again to install PDFium and OpenCV for slide matching. When you see **Ready**, double-click **Lecture Cut.cmd** and [start your first project](README.md#get-started). Use the same launcher every time.

If PowerShell blocks the script, review [setup_player.ps1](setup_player.ps1) first. If you trust it, run it with a policy change limited to this process.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup_player.ps1
```

## Updating LectureCut

Close the player. If you use Git, update your checkout on `main`. If you use a ZIP, extract the complete download into a fresh folder. Keep the new `lecturecut` folder next to `player.py`, `edit.py` and `transcribe.py`. The launchers depend on that folder. Run `setup_player.ps1` again, then open **Lecture Cut.cmd**.

Existing projects stay in their current folders. Press **Ctrl+O** and select `project.json` or `timeline.json` to reopen one. Keep any linked PDFs and external transcripts available.

If you used Windows Credential Manager or installed into a fresh folder, press **Ctrl+K**, paste your key and choose **Save key** once. This creates or updates `.env` beside the launchers. You need write access to this folder. Choose **Use for this session** if the installation is shared or read-only. [Key storage and privacy](PRIVACY.md#keeping-your-key-private)

## Command line only

For the command-line editor, follow steps 1 and 2, then run these commands in place of step 3.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe edit.py --help
```

In the [command-line examples](GUIDE.md#edit-a-video-offline), replace `python` with `.\.venv\Scripts\python.exe` unless you have activated the environment.
