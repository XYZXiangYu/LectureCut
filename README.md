# LectureCut

**Match a video to PDF slides offline, without an API key or transcript.** Editing with a matching saved transcript also works offline. You'll need your own [Google AI Studio API key](https://aistudio.google.com/apikey) for Gemini transcription or speech cut suggestions. Press **Ctrl+K** in the player, paste your key and choose **Save key** to reuse it across launches. [How keys are stored](PRIVACY.md#keeping-your-key-private)

Get a copy-ready transcript and synchronized subtitles from audio or video. You can also shorten pauses, review speech cuts and export an edited MP4.

**[Install LectureCut on Windows](INSTALL.md)** · [Full guide](GUIDE.md) · [Privacy](PRIVACY.md)

> **Tip:** Ask your favourite AI assistant to review this repository for security issues before you install it. If you get stuck during setup, share the error message and ask for help. Leave out API keys and private data.

## Choose a workflow

Double-click **Lecture Cut.cmd**. If a project opens, press **Ctrl+N** for **New project**.

For `Lecture 01.mp4`, Lecture Cut suggests a sibling folder named `Lecture 01_LectureCut`. **Edit video**, **Transcribe** and **Match slides** move the original video into that folder by default. Uncheck **Move the original video** to keep its current path. Audio-only files and PDFs stay in place.

| Choose | What you get |
|---|---|
| **Transcribe** | Full text, synchronized SRT and VTT subtitles, and a searchable player. Choose **Create edit** later to reuse the transcript. |
| **Edit video** | The full pipeline with silence editing, optional AI speech cuts, an editable timeline, subtitles and optional video rendering. |
| **Match slides** | A synchronized PDF viewer and a timeline of every detected slide visit, with manual corrections. |

### Match slides to a video

Choose **Match slides**, select a video and one or more PDFs, then click **Create project**. For an existing video project, open **Slides → Add PDFs**. Click **Match video** to scan the entire original recording. Use **Next review** to check uncertain or brief visits. You can [limit the page ranges, select the presentation area and correct individual visits](GUIDE.md#match-slides-to-a-video).

### Match the lecture transcript to each page

For a slide project with audio, choose **Explanations → Transcribe this video** to add a Gemini transcription or import saved words and match them automatically. Select **Transcribe with Gemini** during **Match slides** setup to scan the video locally while Gemini transcribes the audio. LectureCut matches the words to pages once both finish. Gemini requires your approval before uploading audio. To reuse an external transcript, choose **Link timed transcript**. For projects that already have timed words, choose **Match transcript**. Use **Page text** to read or copy the passages for a page. [Review and correct explanations](GUIDE.md#match-the-transcript-to-slides) offline without an API key.

**[Study slides](GUIDE.md#study-slides)** opens after matching. Read saved annotations or timed passages alongside each slide, pin personal notes and select **Rewatch** to replay the original excerpt. Automatic note generation remains disabled during testing.

### Transcribe a recording

Choose **Transcribe**, select an audio or video file and an empty project folder, then choose Gemini or a saved transcript. Click **Transcribe**. Use **Copy full transcript** to paste the complete text without timestamps or **Open folder** for `transcript.txt`, `transcript.srt` and `transcript.vtt`.

Keep the recording, `project.json` and `raw.json` to [create an edit later](GUIDE.md#create-an-edit-from-a-transcript) without retranscribing.

## Edit your first video

1. Choose **Edit video** in **New project**.
2. Select your recording and a new or empty project folder.
3. Choose a transcript option from the table below.
4. In **Cuts**, choose **Remove** or **Speed up** for pauses. Leave **AI speech cuts** on **Silence only** to keep all spoken passages.
5. Click **Start processing**. The timeline and subtitles are created by default. Check **Render edited.mp4 now** only if you also want an immediate video export.
6. Press **Space** to play. If a cut skips something important, press **R** right after the jump to restore it. Consecutive pauses appear together in the transcript. Choose **Silence cuts** to review them individually.
7. Press **Ctrl+S** to save the project. Press **Ctrl+E**, choose a destination and click **Export** for MP4, SRT and VTT. Export includes unsaved edits and leaves the saved project unchanged. Expand [Advanced export settings](GUIDE.md#advanced-export-settings) only if you want to adjust encoding speed or quality.

| If you have… | Choose in **Transcript** |
| --- | --- |
| A matching `raw.json` with word timestamps | **Use saved transcript** and select the file. This works offline with **Silence only**. |
| Only the recording | Enter your [Gemini API key](GUIDE.md#api-key-and-privacy) and choose **Gemini Transcribe 1**. |

Gemini transcription sends audio to Google. **AI speech cuts** use Gemini Decision 2 to identify filler, retakes, troubleshooting, chatter and tangents. Requesting new suggestions sends transcript text to Google. Review [privacy and sharing](PRIVACY.md) before using either feature.

LectureCut remembers your place in each project and reopens the last one paused where you left off. Press **Ctrl+O** and select `project.json` or [open an existing timeline](GUIDE.md#reopen-a-saved-timeline) with `timeline.json`.

## More help

- [Review cuts and export](GUIDE.md#preview-restore-and-export-in-lecture-cut)
- [Edit offline from the command line](GUIDE.md#edit-a-video-offline)
- [Generate subtitles without editing video](GUIDE.md#transcription-and-standalone-subtitles)

## License

Copyright (c) 2026 XYZXiangYu

LectureCut is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). Third-party dependencies retain their respective licenses.
