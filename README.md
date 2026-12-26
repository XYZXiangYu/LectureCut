# LectureCut

**You'll need your own [Google AI Studio API key](https://aistudio.google.com/apikey)** to transcribe recordings or get cut suggestions from Gemini. If you already have a matching word-level transcript, you can edit offline without a key.

Trim long pauses from recorded lectures, review each cut against the transcript, and export an MP4 with synchronized SRT and WebVTT subtitles. Your original recording stays untouched.

**[Install LectureCut on Windows](INSTALL.md)** · [Full guide](GUIDE.md) · [Privacy](PRIVACY.md)

> **Tip:** Ask your favourite AI assistant to review this repository for security issues before you install it. If you get stuck during setup, share the error message and ask for help. Leave out API keys and private data.

## Edit your first video

1. Double-click **Lecture Cut.cmd** and choose **New video** (Ctrl+N).
2. Select your recording and a new or empty project folder.
3. Choose a transcript option from the table below.
4. In **Cuts**, choose **Remove** or **Speed up** for pauses. Leave **AI speech cuts** on **Silence only** to keep all spoken passages.
5. In **Output**, uncheck **Render edited.mp4** to review before rendering. Click **Start processing**.
6. Press **Space** to play. If a cut skips something important, press **R** right after the jump to restore it. Consecutive pauses appear together in the transcript. Choose **Silence cuts** to review them individually.
7. Press **Ctrl+S** to save the project. Press **Ctrl+E** to [export the current edit](GUIDE.md#export-from-the-player) as MP4, SRT and VTT. Export includes unsaved edits and leaves the saved project unchanged.

| If you have… | Choose in **Transcript** |
| --- | --- |
| A matching `raw.json` with word timestamps | **Use saved transcript** and select the file. This works offline with **Silence only**. |
| Only the recording | Enter your [Gemini API key](GUIDE.md#api-key-and-privacy) and choose **Gemini Transcribe 1**. |

Gemini transcription sends audio to Google. **AI speech cuts** use Gemini Decision 2 to identify filler, retakes, troubleshooting, chatter and tangents. Requesting new suggestions sends transcript text to Google. Review [privacy and sharing](PRIVACY.md) before using either feature.

Keep `timeline.json` and the original video. LectureCut reopens the last project on startup. To [open another edit](GUIDE.md#reopen-a-saved-timeline), press **Ctrl+O** and select its `timeline.json`.

## More help

- [Review cuts and export](GUIDE.md#preview-restore-and-export-in-lecture-cut)
- [Edit offline from the command line](GUIDE.md#edit-a-video-offline)
- [Generate subtitles without editing video](GUIDE.md#transcription-and-standalone-subtitles)

## License

Copyright (c) 2026 XYZXiangYu

LectureCut is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). Third-party dependencies retain their respective licenses.
