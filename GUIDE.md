# LectureCut reference guide

[Quick start](README.md) | [Installation](INSTALL.md) | [Privacy](PRIVACY.md)

## API key and privacy

Use your own key and quota. Never commit a key or share it in an issue. Google may use audio and transcripts for model improvement and human review under its [unpaid data terms](https://aistudio.google.com/docs/terms#data-use-unpaid). Keep private or confidential recordings offline unless you have permission to send them and have verified the applicable data terms.

Read [Privacy and sharing](PRIVACY.md) before uploading anything. [Google's Gemini terms](https://aistudio.google.com/docs/terms#use-restrictions) require eligible professional or business development, age 18+ and supported regions. Consumer use is excluded. Offering clients to users in the EEA, UK or Switzerland requires paid services. Ordinary personal study is not clearly covered. The source includes optional cloud commands even with offline defaults.

For eligible use, open **Gemini API key** in **New video**, or press **Ctrl+K** in the player. **Creation guide** illustrates the controls in [AI Studio](https://aistudio.google.com/apikey). Use a dedicated restricted key. The player masks input and uses a pasted key for this session by default. Saving or clearing a key makes no network request.

| Key source, in priority order | Desktop | CLI |
|---|---|---|
| Key pasted for this session | Until cleared or the player exits | No |
| `GEMINI_API_KEY` environment variable | Automatic | Automatic |
| Windows Credential Manager | Optional **Remember on this PC** when no environment key is set | No |
| `.env` beside the code | Legacy plaintext fallback | Legacy plaintext fallback |

If `GEMINI_API_KEY` is already set, launch the player from that environment. To set it for one PowerShell session without putting the value in command history, use the masked prompt below. Run the desired CLI or player command in the same shell.

```powershell
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Gemini API key' -AsSecureString)).Password
& '.\Lecture Cut.cmd'
Remove-Item Env:\GEMINI_API_KEY
```

The last line clears the variable from this shell. Already launched applications keep their inherited copy. Use **Ctrl+K** to see which source is active. Clearing one source can reveal the next. The app never writes your environment or `.env`.

## Start a new video in Lecture Cut

Open **Lecture Cut.cmd** and click **New video** or press **Ctrl+N**. You can also drag a video onto the launcher. Choose a recording and a new or empty project folder. The suggested folder sits beside the video and gets a unique name so an existing edit stays intact.

1. In **Transcript**, use Gemini Transcribe 1 or select a matching saved `raw.json`. Set an optional language hint and time correction. Audio from the selected video normally uses 0 ms. Speaker detection limits chunks to 15 minutes.
2. In **Cuts**, choose **Remove** (default) or **Speed up** for silences. Set a multiplier from 1× to 32×. At 4×, an eight-second gap after padding takes two seconds. Speech padding stays at normal speed. Set minimum silence and the Silero sensitivity threshold. Choose Gemini Decision 2, a matching `decisions.json`, or **Silence only**. The default confidence threshold for **AI speech cuts** is 0.95.
3. In **Output**, set subtitle line length and line count, H.264 preset and CRF quality. Leave **Render edited.mp4** checked to create the video immediately. Turning it off still creates the timeline and synchronized subtitles.
4. Click **Start processing**. The bar shows the current operation, overall progress and elapsed time. The completed timeline opens paused. **Open folder** reveals `timeline.json`, `raw.json`, local caches, `edited.srt`, `edited.vtt` and the optional `edited.mp4`. Later GUI exports reuse the project's encoding and subtitle settings.

Change **Silences** in the player to try different speeds without rerunning Gemini. Restore a specific pause to keep it at normal speed. AI speech cuts still remove selected speech. The CLI equivalent is `edit.py analyze --silence-speed 4`.

**Preview timing.** The player ends each speed boost slightly early to keep buffered audio from speeding up the next words. A very short pause may play at normal speed in preview. Export uses the timeline boundaries and rounds each accelerated pause to the nearest frame, keeping at least one frame. Background sounds in those pauses rise in pitch.

**Cloud and offline processing.** The dialog shows what will go to Gemini before each run. Cloud transcription sends aligned 16 kHz mono FLAC audio and optional language and speaker settings. Decision scoring sends transcript text. For an offline run, select **Use saved transcript** and either **Use saved scores** or **Silence only**. The saved files must match the recording. Keep these project files private.

**Interruptions.** Cancel stops processing at the next checkpoint. A request already submitted to Gemini can still complete and count toward usage. Click **Retry processing** with the same files, settings and folder to reuse completed work. If the dialog was closed, select the unfinished folder again with the same settings. The player saves completed chunks and pending interaction IDs, reuses finished Silero analysis and resumes scoring from cached batches. For different settings, choose another folder. A completed project can be reopened through **Open**.

## Preview, restore and export in Lecture Cut

Double-click **Lecture Cut.cmd** to reopen the last project paused at the beginning. Lecture Cut remembers the timeline path locally for your user account. Save with **Ctrl+S** to keep changes between sessions. Drag a different timeline JSON onto the launcher to open it instead.

On first launch, Lecture Cut tries `lecture_edit/timeline.json`. If no timeline is available or the last project cannot be reopened, use **Open timeline** in the startup dialog to locate a project or start a new video.

1. **Play the edit.** Press Space to start. Amber marks show silence cuts and purple marks show AI speech cuts. Use **Original** to compare at the same point in the lecture. Click the time bar to seek, or use the arrow keys to move five seconds.
2. **Review the transcript.** Each row shows edited time on the left and original time on the right. For removed passages, the left time is the jump point. Select a row for precise times or search either clock. Click a subtitle to seek. Amber blocks mark removed silence. Purple blocks show the removed words, reason and duration. Select a block and choose **Play edit** or **Play original** to compare the join with the full passage, including 1.1 seconds of context on either side. Double-clicking a block plays the original excerpt. Playback returns to your previous position when the excerpt ends or you press Esc.
3. **Restore a mistake.** Press **R** after a jump to restore and replay the whole skipped interval, including adjoining or overlapping cuts. To restore just one decision, select it and click **Restore**. The **Everything** menu filters the transcript by cut type, restored material or items needing review. **Cut sentence** applies to the whole scored sentence, which may span several subtitles. **Use threshold** clears a manual decision about a sentence.
4. **Tune the threshold.** A lower value removes more speech. The duration and cut list update from the probabilities in the timeline. Manual decisions survive threshold changes. **AI speech cuts** switches this layer off and on without losing those decisions. Timelines with silence cuts alone have no threshold control.
5. **Save deliberately.** Ctrl+Z and Ctrl+Y undo and redo changes. **Save timeline** or Ctrl+S writes the current timeline. Closing with unsaved edits offers Save, Discard and Cancel. The player checks the original video checksum on open and refuses to overwrite a timeline changed by another program.

**Grouped pauses.** In **Everything** and **All decisions**, consecutive silence rows with the same status appear as one block when the search box is empty. For example, a 0.7-second pause and a 1.8-second pause show as 2.5 seconds even if they span a longer passage. The player and exporter still treat each pause separately, preserving speech between them. **Restore** and undo apply to the whole block. To edit a single pause, choose **Silence cuts** or **Restored**, or search for its cut ID.

Ctrl+F searches text, times, cut IDs and reasons. C toggles captions, M toggles mute and F toggles full screen.

### Reopen a saved timeline

1. Press **Ctrl+O** or click **Open** in the player. Playback pauses and the file picker opens in the current timeline’s folder.
2. Browse to the project folder and select `timeline.json` (for example, `lecture_edit/timeline.json`). The `raw.json` file contains the transcript alone. Use **New video** to process a new recording.
3. If the current timeline has unsaved edits, choose **Save** to keep them before switching, **Discard** to switch without saving, or **Cancel** to stay in the current project.

The edit opens paused at the beginning with the saved transcript, subtitle timings, cut decisions, AI speech cut settings and silence speed. Undo and redo history starts fresh. Reopening runs locally without reprocessing the video or calling Gemini.

**If the player reports that the original video is missing or changed**, check the location recorded in `source.path` inside `timeline.json`. Relative paths start from the timeline’s folder. Restore the original recording there. The player checks its SHA-256 checksum, so a re-encoded copy or exported edit won’t work.

### Export from the player

Click **Export** or press **Ctrl+E** and choose an MP4 name. The player writes a video and matching **SRT** and **VTT** subtitle files in the chosen folder. It asks before replacing existing files. Export always uses the edited timeline, including unsaved changes, even when previewing the original. It leaves the saved timeline untouched.

You can keep reviewing while FFmpeg renders. Further changes apply to the next export. The progress bar tracks audio preparation, encoded frames and timing verification. **Cancel** discards unfinished work. **Open folder** reveals the completed files.

Export uses the current silence mode and speed, AI speech cut settings and manual decisions, along with the project's encoding and subtitle settings. The preview speed menu, mute, volume and caption visibility have no effect on the files. For example, choosing **Speed up** at **4×** and watching at **1.5×** exports speech at normal speed and pauses at approximately **4×**.

The player previews the original media through an in-memory libmpv edit list. It makes no API calls and writes no preview video. Captions follow the original word times and hide skipped speech. Export rebuilds subtitle cues on the edited clock and applies short audio fades at joins. To render a saved timeline from the CLI, run `python edit.py render lecture_edit\timeline.json`.

## Edit a video offline

With the virtual environment active, generate the timeline and render in one command.

```powershell
python edit.py analyze "path\to\lecture.mp4" --from-json raw.json --out-dir lecture_edit --render
```

Omit `--render` to inspect the timeline first. The transcript must belong to this recording and use its time origin. For example, if the transcript timestamps are 33 ms late, move them earlier in a separate edit.

```powershell
python edit.py analyze "Input\lecture.mp4" --from-json raw.json --offset-ms -33 --min-silence 1.2 --padding 0.18 --out-dir second_edit --render
```

| Output | Purpose |
|---|---|
| `timeline.json` | Original video path and checksum, frame rate, cut IDs, enabled flags and corrected source-time words |
| `vad.json` | Local Silero speech intervals in seconds, cached by video checksum and VAD settings |
| `edited.mp4` | H.264 video with AAC audio |
| `edited.srt`, `edited.vtt` | Separate selectable subtitle files for the rendered video |

### Review and restore

```powershell
python edit.py list lecture_edit\timeline.json
python edit.py restore lecture_edit\timeline.json cut_0002 cut_0231
python edit.py render lecture_edit\timeline.json --out-dir restored_version
python edit.py enable lecture_edit\timeline.json cut_0002 cut_0231
```

`restore` disables the selected cuts. `enable` reapplies them. These commands only update the timeline. Run `render` after changes to refresh the video and both subtitles. A render replaces matching output files. By default, silence-only exports go beside the timeline and exports with AI speech cuts go in its `semantic` subfolder. Keep the original video in its relative location or update `source.path` if you move it. Its SHA-256 checksum is checked before rendering.

To adjust subtitle layout for an unchanged edit, regenerate the sidecars alone. This only needs the timeline.

```powershell
python edit.py render lecture_edit\timeline.json --subtitles-only --max-chars 38 --max-lines 2
```

### How the edit works

- Silero analyzes the first audio stream locally at 16 kHz. The default `--vad-threshold` is 0.45. A lower value protects more possible speech. If no speech or no words are found, analysis stops.
- `--offset-ms` adds a fixed offset to transcript times before correction. It defaults to zero. Long word tails can be shortened to a nearby speech boundary. Simultaneous zero-length annotations are spread across the available interval. Words without VAD confirmation stay protected.
- Pauses must be free of both corrected words and detected speech. The default `--min-silence 1.2` includes opening and closing gaps. `--padding 0.18` preserves at least 180 ms beside speech where a cut is made. The detector cannot judge silent writing or slide content. Use `list` and `restore` to keep those moments.
- To change detection settings, analyze again in another directory. To reuse `vad.json` in the same directory, pass `--replace-timeline`. This replaces any manual overrides. Keep a copy of the timeline first if needed.
- Cuts use original frame numbers, including `start_frame` and excluding `end_frame`. Enabled cuts are merged. Video is normalized to the project frame rate and selected in one FFmpeg pass. Audio joins use cumulative sample positions and 4 ms fades. Rendering needs temporary disk space for 48 kHz float PCM (about 1.38 GB per hour of stereo) plus the output video.
- Each word is mapped to the edited clock before grouping. Both CLIs support `--max-chars 42`, `--max-lines 2`, `--max-words 14`, `--max-duration 5` and `--pause-threshold 0.6`. The subtitle pause setting is independent of the silence removal threshold. Display timing aims for `--min-duration 0.8`, `--min-gap 0.06`, `--target-cps 17` and `--max-cps 20`. Brief cues can borrow up to 120 ms on either side. Dense speech can exceed the reading-speed target. These display adjustments leave the word and cut timestamps intact.

## AI speech cuts with Gemini Decision 2

After `analyze`, score the transcript associated with the timeline. Rerunning the same command uses the matching cache.

```powershell
python edit.py score lecture_edit\timeline.json --from-json raw.json --threshold 0.95
python edit.py list lecture_edit\timeline.json --semantic --active
python edit.py list lecture_edit\timeline.json --review
python edit.py render lecture_edit\timeline.json
```

`score` verifies the raw file checksum and word order, then sends numbered transcript text and editing criteria to the [Gemini Decisions API](https://aistudio.google.com/docs/decisions-api). The video, audio and raw API metadata stay local. Keep `decisions.json` private because it contains the transcript and every class probability. Each completed batch is saved atomically. Rerun after interruption to request only missing scores. Use `--refresh` only to deliberately rescore. A scoring preview still requests missing scores.

The threshold is the sum of the probabilities for filler, retakes, technical issues, chatter and tangents. Gemini's confidence in its highest-ranked individual label is saved separately. The CLI threshold defaults to 0.85. The example uses 0.95. A sentence shorter than 160 ms or containing a gap of at least 1.2 seconds stays available for manual review even if it exceeds the threshold. Matching Silero boundaries refine cut edges. The renderer removes selected words by index, then remaps the remaining word times.

### Adjust the edit offline

```powershell
python edit.py semantic lecture_edit\timeline.json --threshold 0.85 --preview
python edit.py semantic lecture_edit\timeline.json --threshold 0.85
python edit.py restore lecture_edit\timeline.json sem_s0017
python edit.py enable lecture_edit\timeline.json sem_s0017
python edit.py auto lecture_edit\timeline.json sem_s0017
python edit.py semantic lecture_edit\timeline.json --off
python edit.py semantic lecture_edit\timeline.json --threshold 0.95
python edit.py render lecture_edit\timeline.json
```

`restore` and `enable` pin a decision across threshold changes. `auto` clears the pin. `--off` bypasses AI speech cuts, including pinned cuts, while preserving all silence edits and override settings.

### Decisions API limits

The scorer defaults to `--rpm-limit 200 --tpm-limit 50000 --rpd-limit 10000`. It holds back 5% of the token budget, so a request can use at most 47,500 estimated tokens. `--batch-size 275` is an upper bound. The scorer includes the repeated rubric, target text and neighboring context in its estimate, splits large batches and accounts for actual usage after each response.

Every attempt, including a retry, reserves quota in `.decision-usage.sqlite3` beside the code. This local file holds counters and timestamps only. Runs from this project share a 62-second window and a daily counter that resets at midnight Pacific. At the daily cap, scoring stops with earlier batches cached. A 429 triggers a cooldown that honors the server's retry time. Other applications using the same Google project can consume quota independently. Set lower budgets here when sharing a project. Check your [Gemini API limits](https://aistudio.google.com/docs/rate-limits#gemini-decision-2) before raising them.

## Transcription and standalone subtitles

### Basic `.srt` generation
```powershell
python transcribe.py path\to\audio.mp3
```

### Save raw JSON so you can tweak subtitle timing without re-calling the API
```powershell
python transcribe.py path\to\audio.mp3 --save-raw raw_transcript.json
```

You can then regenerate subtitles with shorter lines or tighter pauses offline.

```powershell
python transcribe.py raw_transcript.json --from-json --max-chars 32 --max-lines 1 --pause-threshold 0.4 -o tight.srt
```

### WebVTT + Speaker labels (audio <= 15 minutes)
```powershell
python transcribe.py interview.mp3 --format vtt --diarize
```

### Resume an interrupted background job
```powershell
python transcribe.py --resume "YOUR_INTERACTION_ID" --save-raw podcast.json -o podcast.srt
```

## Run tests
```powershell
python -m unittest discover
```
