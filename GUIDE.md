# LectureCut reference guide

[Quick start](README.md) | [Installation](INSTALL.md) | [Privacy](PRIVACY.md)

## API key and privacy

Use your own key and quota. Never commit a key or share it in an issue. Google may use audio and transcripts for model improvement and human review under its [unpaid data terms](https://aistudio.google.com/docs/terms#data-use-unpaid). Keep private or confidential recordings offline unless you have permission to send them and have verified the applicable data terms.

Read [Privacy and sharing](PRIVACY.md) before uploading anything. [Google's Gemini terms](https://aistudio.google.com/docs/terms#use-restrictions) require eligible professional or business development, age 18+ and supported regions. Consumer use is excluded. Offering clients to users in the EEA, UK or Switzerland requires paid services. Ordinary personal study is not clearly covered. The source includes optional cloud commands even with offline defaults.

For eligible use, open **Gemini API key** in **Transcribe** or **Edit video**, or press **Ctrl+K** in the player. **Creation guide** illustrates the controls in [AI Studio](https://aistudio.google.com/apikey). Use a dedicated restricted key. Paste the key and press **Enter** or choose **Save key**. Lecture Cut creates or updates `.env` beside the app and reads it on future launches. No manual file editing or network request is needed. The file contains the key in plain text. On a shared computer, choose **Use for this session** instead.

Use **Ctrl+K** to replace or remove the saved key. If a temporary key is active, clear it first. Older keys in Windows Credential Manager are left untouched. Paste your key once to switch to the new storage.

| Key source | Desktop priority | CLI priority |
|---|---|---|
| Key pasted for this session | First | Unavailable |
| `GEMINI_API_KEY` in the app's `.env` | Second | Second |
| `GEMINI_API_KEY` in the launch environment | Third | First |

If `GEMINI_API_KEY` is already set, launch the player from that environment. To set it for one PowerShell session without putting the value in command history, use the masked prompt below. Run the desired CLI or player command in the same shell.

```powershell
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Gemini API key' -AsSecureString)).Password
& '.\Lecture Cut.cmd'
Remove-Item Env:\GEMINI_API_KEY
```

The last line clears the variable from this shell. Already launched applications keep their inherited copy. Use **Ctrl+K** to see which source is active. Clearing one source can reveal the next. The app never writes your environment or `.env`.

## Project folders and original videos

For both **Edit video** and **Transcribe**, selecting `Lecture 01.mp4` suggests `Lecture 01_LectureCut` beside the recording. If that folder exists, the next suggestion is `Lecture 01_LectureCut (2)`. You can choose another empty folder.

For a single project, **Move the original video into this folder after processing** is checked by default. The player verifies the video and stores its new location relative to the project file. Keep the whole folder together when moving or backing up the project. Deleting the folder may delete your only copy of the recording.

Uncheck the box if an existing project or another app relies on the current video path. Audio-only files stay in place. Creating an edit from a video transcript keeps the video where you put it. When linking a video to an audio transcript, you can choose whether to move the newly selected video. Opening an existing project never moves its files.

## Batch processing

1. Open **New project → Batch processing**. From the player, **Ctrl+N** opens **New project**.
2. Choose **Edit video**, **Transcribe** or **Match slides**. Select one or more recordings, choose settings and click **Add to queue**. Repeat to mix tasks or settings. Each row creates a separate project. The original files stay in place.
3. Use **Move up**, **Move down** or **Remove** to adjust the order. Select a row to see its destination. When you select several recordings together, each gets a new folder beside the recording. Add files individually to choose specific folders or supply saved transcripts and scores.
4. Review **Gemini receives** for each row. For cloud work, check the key and confirm permission for the entire selection. Click **Start batch**. Projects run one at a time. When the queue stops or finishes, select a completed row and choose **Open project**.

**Edit video** saves an editable timeline and subtitles. Select **Render edited.mp4 now** for a video export too. **Transcribe** saves the full text, subtitles and timed words. **Match slides** scans automatically using the PDFs you selected for that group. Add a separate group for different PDFs. To get a single project with both slides and text, check **Transcribe with Gemini** in the slide setup. This also matches the transcript to the identified slides.

**Stopping and retrying.** A file error leaves other rows free to run. **Stop batch** cancels at the next checkpoint, including during a retry countdown. A submitted request can still count toward usage. Fix the issue and choose **Retry unfinished** to skip completed projects and reuse saved progress. The queue stays in memory until you close it or open a project. Saved projects and partial files remain on disk.

**Busy responses and quota.** LectureCut waits at least two minutes after a temporary rate limit (429) or a busy server (503, including `UNAVAILABLE`), and longer if Gemini asks. Each audio chunk gets one submission and up to five retries per run. A failed background job counts toward the same limit. LectureCut reuses the uploaded audio for those retries. If checking an accepted job fails, it retries the check using the same interaction ID. If the daily budget runs out, remaining cloud rows are skipped and offline work continues.

If a row fails during **Audio 2/2**, choose **Retry unfinished** after the queue stops. LectureCut keeps the first chunk and resumes the second. If you have closed the queue, add an unfinished **Edit video** or **Transcribe** recording on its own and select the same project folder and settings.

For **Match slides** with transcription, scanning and transcription run together. A completed scan survives a transcription failure, and a failed scan can be retried offline once the transcript is saved. If you have closed the queue, open the existing slide project to continue.

All rows use the same active key. Desktop and command-line runs from the same installation share local counters per key and model. Transcription allows up to 30 requests per minute, 95,000 estimated input tokens per minute and 300 requests per Pacific day. Each new model submission reserves quota, including retries. [Google applies limits per project](https://aistudio.google.com/docs/rate-limits#gemini-transcribe-1), so other keys and apps can consume the same quota. Check [AI Studio](https://aistudio.google.com/rate-limit) for your active limits.

## Match slides to a video

1. In **New project**, choose **Match slides**. Select a video, one or more PDF files and a new or empty project folder. **Create project** moves the video into the folder by default and leaves PDFs in place. Uncheck **Move the original video** if another project needs its current path. Silent videos work too. To use an existing video project, open **Slides → Add PDFs**.
2. Leave the entire deck selected even if the lecture starts halfway through. The matcher can skip pages, jump backward and switch between PDFs in any order. If you know the material covered, **PDFs** lets you limit the first and last eligible page of each file. Use the PDF page position starting at 1, which can differ from printed slide numbers.
3. Click **Match video**. The scan runs locally against the original video without using speech or an API key. If the presentation is small or off-center, pause on a clear frame, choose **Area**, drag around the slide and run **Match video** again. The area applies to the whole recording. Choose **Use automatic detection** to reset it. Cancelling leaves the last completed match intact.
4. Click a row or the slide bar below the video to seek. The slide bar always uses original time. A visit inside a removed section can open the **Original** view. **Follow video** keeps the PDF in sync with playback. Browse with the page arrows, page number or PDF selector, then use **Visits** to jump to any occurrence of that page. Click the preview to enlarge it.
5. Use **Next review** to cycle through amber intervals. These include unknown slides, weak or visually similar matches, partial animations and visits shorter than two seconds. **Look-ahead build** means a clearer frame up to 20 seconds later helped identify an earlier partial slide. **Diagram match** means the matcher compared outlines to account for differences in shading. A score measures visual similarity. It is not a calibrated probability. Look at the actual video when deciding between similar pages.

### Correct a match

- **Confirm** applies the displayed PDF page to the entire selected interval. **Set from here** splits the interval at the playhead and applies the page until the next boundary.
- Use **•••** for a segment with no slide, to merge a spurious interval into the previous one, or to unlock a correction for rematching. Violet marks indicate changes saved by hand. To exclude a page used by a locked interval, first unlock or reassign that interval.
- You can also mark pages before running the first scan. Each such marker stops at the next manual or detected change. Later scans preserve the exact confirmed intervals. Changes save automatically to `slide_alignment.json` alongside the project. Reopen `project.json` or `timeline.json` to continue. Add a moved PDF again to relink the same file.
- In **Slides**, **Alt+G** focuses the page field. Enter a page and press **Enter** to preview or **Alt+Enter** to confirm. **Alt+Left** and **Alt+Right** assign the previous or next PDF page from the current time. **Alt+B** marks no slide from here. **Alt+Down** jumps to the next review. **Ctrl+Z** and **Ctrl+Y** undo and redo slide changes independently of timeline edits.

The scan samples four times per second and requires two consecutive samples for a change. Very short flashes may be missed. Identical pages, animations, writing over the slides and camera views can be ambiguous. A page match describes what was visible on screen. Slide matching leaves transcripts, video edits and exports unchanged.

## Match the transcript to slides

Use **Slides** to correct which page is visible. Use **Explanations** to correct which page the speaker is discussing. For example, the professor might advance to a diagram while finishing a definition from the previous page. You can keep that sentence with the definition and link the diagram as a related page.

1. Open a video project and [match its slides](#match-slides-to-a-video). At least one slide visit is required. Manual slide markers work too.
2. Select **Explanations**. A transcribed or edited video already has timed words. For a slide-only project with audio, choose **Transcribe this video**. Review the Gemini upload and quota notice or choose **Use saved transcript** for offline import. **Add transcript** saves the words, text and subtitles in the current folder and starts matching automatically. Existing slide corrections stay intact. For a new slide project, Lecture Cut scans the video locally while Gemini transcribes the audio. Once both finish, it matches the timed words to the slides. If the scan fails, the transcript remains available. Retry **Slides → Match video**, then choose **Explanations → Match transcript**. You can also select **Transcribe with Gemini** when creating a slide project.
   To keep a transcript in another folder, choose **Link timed transcript** and select a matching LectureCut `project.json`, `timeline.json` or word-timed `raw.json`. Keep that file in place. A project or timeline includes a recording checksum. When using raw words, check that they refer to the same recording and start time.
3. If matching hasn't started automatically, click **Match transcript**. Local matching uses the original word times, including speech removed from the edit. The player separates sentences, speaker changes and clauses, compares the words with text from the PDF pages, and checks whether a thought continues or introduces another topic. Briefly visible pages receive less weight. This works offline with no model download.
4. Choose **Next review** or the **Needs review** filter to inspect uncertain passages. The PDF preview shows the primary assignment. **On screen** lists the visible pages during the passage. Click the preview to enlarge it, or use **•••** to view another relevant page. **Play passage** plays the original excerpt, including material removed from the edit. Press **Esc** to return early.
5. Choose any PDF page in the filter, including pages with zero passages. The list includes passages linked as **Related**. **Page text** shows only words primarily assigned to that page and lets you copy them. **General discussion** keeps the last slide visible at that point in the recording without assigning the speech to it.

### Study slides

After the first transcript match, **Study slides** opens with the PDF on the left and timed passages on the right. Use the arrow keys to browse every page in PDF order. **No passages** marks pages without assigned speech. Matching limits still apply when scanning. If the project already contains compatible saved annotations, **Locate** highlights their targets and **Original words** reveals the source. Otherwise the reader shows the transcript directly.

Choose **Rewatch** to play the original passage, including material removed from an edit. Playback returns to the reader when the excerpt ends. Choose **Back to slides** or press **Esc** to return early. **Open player** returns to the editing and matching controls.

Choose **Add note** to write a personal note. To pin it to the PDF, select the passage timestamp, right-click the desired point on the slide and save. Click a numbered pin to find the passage. Clear the note text and save to remove the note and its pin.

### Correct an explanation

- **Assign…** lets you choose any eligible page of any linked PDF and check additional related pages. Related links never create extra copies of the original words. The **•••** menu also offers quick reassignment to another visible page.
- **Split…** starts a second passage at the chosen word. Use **••• → Move boundary with next passage…** to adjust where two adjacent passages meet. Review both text previews before saving. Splitting or moving a boundary locks both resulting passages.
- **Confirm** locks a passage. **Unlock** makes it eligible for the next **Rematch**. If the visual visits, page ranges or word times change, rematch to update automatic assignments. You may need to restore a removed PDF, reassign a passage or unlock it first.
- The player saves `explanations.json` automatically. **Ctrl+Z** and **Ctrl+Y** undo and redo changes in the active panel. **Alt+Down** jumps to the next review. **Alt+Enter** confirms or unlocks the selected passage. Reopen `project.json` or `timeline.json` to continue.

Each original word has exactly one primary assignment, including unassigned discussion. This preserves the supplied transcript, including transcription errors. Matching uses page text, timing and local rules for transitions, with language cues mainly in English and some Italian. Image-only pages rely more heavily on timing and words repeated during the lecture. Similar diagrams, references to older topics and mistimed words can require manual correction.

## Transcribe audio or video

1. Launch **Lecture Cut.cmd**. From the player, click **New project** or press **Ctrl+N**. Choose **Transcribe**.
2. Select a recording and a new or empty project folder. Use **Gemini Transcribe 1** for a new transcription or **Use saved transcript** with a matching word-level JSON for offline processing. Language hints and speaker detection are optional for Gemini.
3. In **Output**, set subtitle width and line count. Click **Transcribe**. This workflow skips silence detection, AI cut scoring and video rendering.
4. Click a subtitle to seek or press **Ctrl+F** to search. **Copy full transcript** copies every paragraph, even while search results are filtered. **Full text** opens a selectable text view. The text contains no cue numbers, timestamps or subtitle line breaks.

**Open folder** shows the original recording's outputs.

| File | Purpose |
|---|---|
| `transcript.txt` | UTF-8 paragraphs for pasting into notes, with speaker labels when available |
| `transcript.srt` and `transcript.vtt` | Timed captions on the original recording's clock |
| `raw.json` | Original transcription data with word timings, required for creating an edit |
| `project.json` | Reopens the project with **Ctrl+O** |

## Create an edit from a transcript

1. Open `project.json` and choose **Create edit**. Keep the original recording and `raw.json` in place. Lecture Cut checks the transcript and reuses it without submitting audio again.
2. For an audio-only project, select the corresponding video. Check that the start and content match. Lecture Cut rejects a duration difference over one second, but equal duration alone cannot verify alignment.
3. Set silence and speech cut options. **Silence only** runs locally. **Gemini Decision 2** sends transcript text for scoring and uses separate quota. Use **Output** to adjust subtitle and video settings.
4. Click **Create edit**. The editor opens near your previous position. The original TXT, SRT and VTT remain in the folder alongside `timeline.json`, `edited.srt`, `edited.vtt` and the optional `edited.mp4`. Opening `project.json` now opens the edit. **Full text** still includes the original speech, even where you made cuts.

If processing stops, reopen `project.json` and use **Create edit** with the same settings to retry. Keep the original `raw.json` unchanged.

## Start a new video in Lecture Cut

Open **Lecture Cut.cmd** and choose **Edit video**. Press **Ctrl+N** from the player to see all workflows. You can also drag a video onto the launcher. Choose a recording and a new or empty project folder. The suggested folder sits beside the video and gets a unique name so an existing edit stays intact.

1. In **Transcript**, use Gemini Transcribe 1 or select a matching saved `raw.json`. Set an optional language hint and time correction. Audio from the selected video normally uses 0 ms. Speaker detection limits chunks to 15 minutes.
2. In **Cuts**, choose **Remove** (default) or **Speed up** for silences. Set a multiplier from 1× to 32×. At 4×, an eight-second gap after padding takes two seconds. Speech padding stays at normal speed. Set minimum silence and the Silero sensitivity threshold. Choose Gemini Decision 2, a matching `decisions.json`, or **Silence only**. The default confidence threshold for **AI speech cuts** is 0.95.
3. In **Output**, set subtitle line length and line count. **Render edited.mp4 now** starts unchecked for both **Edit video** and **Create edit**. Leave it off to review the timeline and subtitles before exporting with **Ctrl+E**. Check it to render during processing. You can then [choose how subtitles appear in the video](#export-from-the-player) and expand **Advanced export settings** to choose the project's encoding defaults. In a batch, these choices apply to every recording added together.
4. Click **Start processing**. The bar shows the current operation, overall progress and elapsed time. The completed timeline opens paused. **Open folder** reveals `timeline.json`, `raw.json`, local caches, `edited.srt`, `edited.vtt` and the optional `edited.mp4`. Later GUI exports reuse the project's encoding and subtitle settings.

Change **Silences** in the player to try different speeds without rerunning Gemini. Restore a specific pause to keep it at normal speed. AI speech cuts still remove selected speech. The CLI equivalent is `edit.py analyze --silence-speed 4`.

**Preview timing.** The player ends each speed boost slightly early to keep buffered audio from speeding up the next words. A very short pause may play at normal speed in preview. Export uses the timeline boundaries and rounds each accelerated pause to the nearest frame, keeping at least one frame. Background sounds in those pauses rise in pitch.

**Cloud and offline processing.** The dialog shows what will go to Gemini before each run. Cloud transcription sends aligned 16 kHz mono FLAC audio and optional language and speaker settings. Decision scoring sends transcript text. For an offline run, select **Use saved transcript** and either **Use saved scores** or **Silence only**. The saved files must match the recording. Keep these project files private.

**Interruptions.** Cancel stops processing at the next checkpoint. A request already submitted to Gemini can still complete and count toward usage. Click **Retry processing** with the same files, settings and folder to reuse completed work. If the dialog was closed, select the unfinished folder again with the same settings. The player saves completed chunks and pending interaction IDs, reuses finished Silero analysis and resumes scoring from cached batches. For different settings, choose another folder. A completed project can be reopened through **Open**.

## Preview, restore and export in Lecture Cut

Double-click **Lecture Cut.cmd** to reopen the last project paused where you left off. Lecture Cut remembers your place automatically when you switch projects or close the player. Save edits separately with **Ctrl+S**. Drag a different timeline JSON onto the launcher to open it instead.

On first launch, Lecture Cut tries `lecture_edit/timeline.json`. If no timeline is available or the last project cannot be reopened, use **Open existing project** in the startup dialog or choose a workflow.

1. **Play the edit.** Press Space to start. Amber marks show silence cuts and purple marks show AI speech cuts. Use **Original** to compare at the same point in the lecture. Click the time bar to seek, or use the arrow keys to move five seconds.
2. **Review the transcript.** Each row shows edited time on the left and original time on the right. For removed passages, the left time is the jump point. Select a row for precise times or search either clock. Click a subtitle to seek. Amber blocks mark removed silence. Purple blocks show the removed words, reason and duration. Select a block and choose **Play edit** or **Play original** to compare the join with the full passage, including 1.1 seconds of context on either side. Double-clicking a block plays the original excerpt. Playback returns to your previous position when the excerpt ends or you press Esc.
3. **Restore a mistake.** Press **R** after a jump to restore and replay the whole skipped interval, including adjoining or overlapping cuts. To restore just one decision, select it and click **Restore**. The **Everything** menu filters the transcript by cut type, restored material or items needing review. **Cut sentence** applies to the whole scored sentence, which may span several subtitles. **Use threshold** clears a manual decision about a sentence.
4. **Tune the threshold.** A lower value removes more speech. The duration and cut list update from the probabilities in the timeline. Manual decisions survive threshold changes. **AI speech cuts** switches this layer off and on without losing those decisions. Timelines with silence cuts alone have no threshold control.
5. **Save deliberately.** Ctrl+Z and Ctrl+Y undo and redo changes. **Save timeline** or Ctrl+S writes the current timeline. Closing with unsaved edits offers Save, Discard and Cancel. The player checks the original video checksum on open and refuses to overwrite a timeline changed by another program.

**Playback speed.** Below the video, choose a preset or select the speed, type a number from 0.25 to 4 and press **Enter**. Both `1.35` and `1,35` work. Choose **1×** to return to normal speed. This setting only affects playback.

In **Edited**, the playback multiplier also applies to accelerated pauses. With playback at 2× and silences at 4×, speech plays at 2× and pauses reach about 8×. Very short pauses may play at the speech rate. **Original** uses only the playback multiplier. Export uses only the silence multiplier.

**Grouped pauses.** In **Everything** and **All decisions**, consecutive silence rows with the same status appear as one block when the search box is empty. For example, a 0.7-second pause and a 1.8-second pause show as 2.5 seconds even if they span a longer passage. The player and exporter still treat each pause separately, preserving speech between them. **Restore** and undo apply to the whole block. To edit a single pause, choose **Silence cuts** or **Restored**, or search for its cut ID.

Ctrl+F searches text, times, cut IDs and reasons. C toggles captions, M toggles mute and F toggles full screen.

### Reopen a saved timeline

1. Press **Ctrl+O** or click **Open** in the player. Playback pauses and the file picker opens in the current timeline’s folder.
2. Browse to the project folder and select `timeline.json` (for example, `lecture_edit/timeline.json`) or `project.json` for a project started with **Transcribe** or **Match slides**. The `raw.json` file is a transcript input. Use **New project** to process a new recording.
3. If the current timeline has unsaved edits, choose **Save** to keep them before switching, **Discard** to switch without saving, or **Cancel** to stay in the current project.

The project opens paused in **Edited** at the saved point in the original recording. If that point falls inside a removed passage, playback resumes at the next kept frame. Closing during a **Play edit** or **Play original** excerpt preserves your position before the excerpt. New projects and projects played to the end start at the beginning.

The saved transcript, subtitle timings, cut decisions, AI speech cut settings and silence speed reload locally without reprocessing the video or calling Gemini. Undo and redo history starts fresh.

**If the player reports that the original video is missing or changed**, check the location recorded in `source.path` inside `timeline.json`. Relative paths start from the timeline’s folder. Restore the original recording there. The player checks its SHA-256 checksum, so a re-encoded copy or exported edit won’t work.

### Export from the player

Click **Export** or press **Ctrl+E** in the editing player. Edit the suggested filename or use **Browse** to choose a destination. Click **Export** in the dialog to write an MP4 video and matching **SRT** and **VTT** subtitles. The player asks before replacing existing files. Export always uses the edited timeline, including unsaved changes, even when previewing the original. It leaves the saved timeline untouched.

| Subtitle option | What viewers see |
|---|---|
| **Embed subtitles in MP4** | A selectable subtitle track. Viewers can switch captions on or off in a compatible player. |
| **Burn subtitles into video** | Permanent captions drawn near the bottom of the picture. They stay visible in every player, even if you share only the MP4. |
| Both | One MP4 with permanent captions and a selectable track. If captions appear twice, turn off the player's subtitle track. |

Both options start unchecked unless you enabled them when creating the edit. The separate SRT and VTT files are always saved. Changes in **Ctrl+E** apply to that export only. Burning captions requires FFmpeg with the `subtitles` filter (libass).

You can keep reviewing while FFmpeg renders. Further changes apply to the next export. The progress bar tracks audio preparation, encoded frames and timing verification. **Cancel** discards unfinished work. **Open folder** reveals the completed files.

Export uses the current silence mode and speed, AI speech cut settings and manual decisions, along with the project's encoding and subtitle settings. The preview speed menu, mute, volume and caption visibility have no effect on the files. For example, choosing **Speed up** at **4×** and watching at **1.5×** exports speech at normal speed and pauses at approximately **4×**.

The player previews the original media through an in-memory libmpv edit list. It makes no API calls and writes no preview video. Captions follow the original word times and hide skipped speech. Export rebuilds subtitle cues on the edited clock and applies short audio fades at joins. To render a saved timeline from the CLI, run `python edit.py render lecture_edit\timeline.json`.

#### Advanced export settings

The section starts collapsed. Leave it closed to use the project's saved settings. New projects default to **veryfast** and **CRF 19**.

| Control | What it changes |
|---|---|
| **H.264 preset** | Faster presets finish sooner. Slower presets spend more time on compression and can reduce file size at similar quality. |
| **Quality (CRF)** | Lower values preserve more detail and usually produce larger files. Higher values allow more compression. |

Changes made in **Ctrl+E** apply to that export only, even if you collapse the section before clicking **Export**. Reopening the dialog loads the project defaults again. These controls affect only the MP4 video. Transcription, playback, cut timing and subtitles stay the same.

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
| `edited.mp4` | H.264 video with AAC audio and optional permanent captions, a selectable subtitle track or both |
| `edited.srt`, `edited.vtt` | Separate selectable subtitle files for the rendered video |

### Review and restore

```powershell
python edit.py list lecture_edit\timeline.json
python edit.py restore lecture_edit\timeline.json cut_0002 cut_0231
python edit.py render lecture_edit\timeline.json --out-dir restored_version
python edit.py enable lecture_edit\timeline.json cut_0002 cut_0231
```

`restore` disables the selected cuts. `enable` reapplies them. These commands only update the timeline. Run `render` after changes to refresh the video and both subtitles. A render replaces matching output files. By default, silence-only exports go beside the timeline and exports with AI speech cuts go in its `semantic` subfolder. Keep the original video in its relative location or update `source.path` if you move it. Its SHA-256 checksum is checked before rendering.

Use `--burn-subtitles` for permanently visible captions or `--embed-subtitles` for a selectable track. You can combine them. Either flag also turns on rendering with `analyze`.

```powershell
python edit.py render lecture_edit\timeline.json --burn-subtitles
python edit.py render lecture_edit\timeline.json --embed-subtitles --out-dir selectable
```

To adjust subtitle layout for an unchanged edit, regenerate the sidecars alone. This only needs the timeline. It leaves any track inside the MP4 unchanged.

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

Every attempt, including a retry, reserves quota in `.decision-usage.sqlite3` beside the code. Transcription uses `.transcribe-usage.sqlite3`. Both store a key fingerprint, counters and timestamps. Runs share a 62-second window and a daily counter that resets at midnight Pacific. At the daily cap, scoring stops with earlier batches cached. See [Batch processing](#batch-processing) for retry behavior. Set lower budgets when sharing a project. Check your [Gemini API limits](https://aistudio.google.com/docs/rate-limits#gemini-decision-2) before raising them.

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

## Repository layout

Run `player.py`, `edit.py` or `transcribe.py` from the repository root. These launchers keep existing shortcuts and commands working. The application code lives in [lecturecut](lecturecut/).

| Folder | What belongs here |
|---|---|
| [lecturecut/ui](lecturecut/ui/) | Player, study view, panels, dialogs and shared Qt widgets |
| [lecturecut/slides](lecturecut/slides/) | PDF pages, video frame matching and transcript alignment |
| [lecturecut/editing](lecturecut/editing/) | Timeline, cuts, preview timing and export |
| [lecturecut/gemini](lecturecut/gemini/) | Transcription, speech cut suggestions, request limits and API keys |
| [lecturecut/subtitles](lecturecut/subtitles/) | Word timing, caption grouping and subtitle formats |
| [tests](tests/) | Automated tests for the application and desktop workflows |

[pipeline.py](lecturecut/pipeline.py) coordinates processing across features. [media.py](lecturecut/media.py) handles shared media operations. [paths.py](lecturecut/paths.py) locates the application root, where local settings such as `.env` stay.

## Run tests

From the folder containing the launchers, use the Python environment created during [installation](INSTALL.md). The full suite includes desktop and media tests that need the player dependencies and FFmpeg.

```powershell
python -m unittest discover
```

For a focused check, run `python -m unittest tests.test_slides` for video matching or `python -m unittest tests.test_explanations` for transcript alignment. See the [repository layout](#repository-layout) for the corresponding application modules.
