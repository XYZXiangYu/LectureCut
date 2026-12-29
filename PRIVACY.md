# Lecture Cut privacy and sharing

Lecture Cut runs on your computer. The maintainer receives no telemetry, keys, recordings or transcripts from the app. Lecture Cut does not sell data or use advertising. Installation downloads software from package repositories and GitHub. Opening a help link sends your browser to the named site.

## Local editing

**Match slides** decodes the video and renders PDF pages locally. Slide matching needs no API key. If you also choose Gemini transcription, the app requests permission to send extracted audio while the video scan runs locally. New slide projects move the video into the project folder by default and link PDFs in place. The file `slide_alignment.json` beside the project records video and PDF checksums, PDF paths and page ranges, an optional presentation area, time intervals, scores and corrections. It contains no rendered page images or video frames. Keep it private along with the project.

**Explanations** matches the original transcript to slides locally, including speech removed from an edit. PDF text is cached in memory. The file `explanations.json` in the project folder contains word ranges, page assignments, related pages, review decisions, source checksums and the path of any linked transcript. It references the original words. Keep the sources and both alignment files together when backing up the project. Choosing **Copy text** places the selected page transcript on the system clipboard.

After setup, you can import a matching saved transcript and choose **Silence only** or **Use saved scores**. Detection, review, threshold changes, playback and export work locally. These actions require no Gemini key. Starting a new cloud job is a separate choice.

The desktop player stores the full path of the last successfully opened timeline in your local user settings. Opening another project replaces that path. The player also keeps a separate playback position for each project in the same settings, keyed by a hash of the timeline path and recording checksum. Moving or renaming the timeline starts a new position history. Positions stay on this computer and are excluded from timeline files and exports.

Your project may contain the original path and checksum, full transcript (including deleted speech), speaker labels, timestamps, interaction IDs, model responses, scores, subtitles, a timeline and rendered video. The editor uses temporary audio files. Interrupted jobs may leave partial files. Local usage databases hold request timing, quota counters and a SHA-256 fingerprint of the API key. They contain no raw keys or lecture content. Protect these files and any backups or synced copies. Delete them locally when no longer needed. Removing a cut from playback does not erase the underlying content.

Single desktop projects move the original video into the project folder by default. Check whether that folder is shared or synced before processing. Uncheck **Move the original video** to keep it at its current location. Back up the recording before deleting a project folder.

**Batch processing** leaves recordings and PDFs in place. The queue stays in memory. Review each row's **Gemini receives** column before starting. One confirmation covers all cloud jobs in the queue, including automatic retries. Stopping the queue cannot recall a request already sent.

**Transcribe** saves the complete recording's text and captions locally. **Create edit** reuses the saved transcription and preserves those originals. **Copy full transcript** places all speech on the system clipboard, including passages hidden by search or removed from the edit. Check clipboard history and sync settings before copying sensitive material.

**Study slides** reads compatible saved annotations from `annotations.json` locally. Personal notes and pin positions are stored in `study_notes.json` beside the project, without changing your PDF. Include these files when backing up notes. Keep the app's separate `.env` file out of shared copies and project archives.

## Optional Google Gemini requests

Only send material you have the right to process and share with Google. Check university policy and permissions for the lecturer, participants, slides and voices. Permission to record a class may be narrower than permission to upload it or distribute a transcript. See the [Google APIs terms](https://developers.google.com/terms#b_submission_of_content).

- **Transcription** sends audio to Google's Files and Interactions APIs with your key, model settings and optional language or speaker settings. The desktop workflow extracts mono audio. The standalone CLI can upload an audio-only file directly, including any embedded tags. Use a sanitized audio copy if those details are private.
- **Scoring** sends transcript passages, neighboring text and editing instructions to Google. Cached scores allow later changes to the threshold offline.
- **Retention** — The app attempts to delete each uploaded file after transcription, including on processing failures. Unremoved [Files API uploads](https://aistudio.google.com/docs/files) expire after 48 hours. Background transcription requires a [stored interaction](https://aistudio.google.com/docs/interactions-overview#data-storage-retention). Removing a file, local project or key does not delete the interaction. A submitted job may finish and incur charges even after cancellation.
- **Google's handling** — Under [unpaid data terms](https://aistudio.google.com/docs/terms#data-use-unpaid), Google can use inputs and outputs for improvement and human review. Keep personal, sensitive and confidential information out of those requests. [Paid data terms](https://aistudio.google.com/docs/terms#data-use-paid) exclude product improvement by default but allow limited logging. They also apply to unpaid quota in the EEA, UK and Switzerland. This regional data rule is separate from the paid-service requirement for offering clients.

## Keeping your key private

Use a dedicated [Gemini API key](https://aistudio.google.com/docs/api-key#security) restricted to the Generative Language API. Monitor quota and billing. Never share keys, include a developer key in a release or paste a key into a bug report. Revoke a leaked key immediately in [AI Studio](https://aistudio.google.com/apikey). Clearing a local key does not revoke it.

**Save key** writes `GEMINI_API_KEY` in plain text to `.env` beside the app. Anyone with access to the file can read the key. Git ignores it, but copying or archiving the app folder may include it. Keep the file private and clear clipboard history after pasting sensitive values.

- **Use for this session** keeps the key in memory until you clear it or close the player. A running job can retain its copy until it finishes.
- Press **Ctrl+K** to clear a temporary key or remove the saved entry. The player checks the temporary key first, then `.env`, then the launch environment. The CLI checks the launch environment before `.env`. Removing a key can activate another source.
- Lecture Cut leaves system settings and existing Windows Credential Manager entries untouched. You can remove the old `LectureCut/GeminiDeveloperAPI` entry in Windows Credentials.
- The app passes the chosen key to the Google SDK separately from project settings. It removes Google API key variables from FFmpeg and ffprobe environments.

## Before distributing the project

[Gemini's terms](https://aistudio.google.com/docs/terms#use-restrictions) cover developers using the service for professional or business purposes and exclude consumer use. Users must be 18 or older. Clients directed at or likely to be accessed by minors are excluded. Use is restricted to [supported regions](https://aistudio.google.com/docs/available-regions). Offering an API client to users in the EEA, UK or Switzerland requires paid services. The terms do not state an exemption for publishing source code or using individual keys.

For ordinary student study, distribute an offline-only edition unless Google confirms eligibility. This source still includes optional cloud features. Review institutional requirements before making those available. Publish a privacy notice matching your actual deployment.

Share reviewed source files only. A `.gitignore` file cannot protect files already committed or a ZIP of your working directory. Check staged files and history, preserve the [LectureCut license](LICENSE) and review dependency licenses, especially if distributing [FFmpeg](https://ffmpeg.org/legal.html), [Qt](https://doc.qt.io/qtforpython-6/licenses.html) or [mpv](https://github.com/mpv-player/mpv/blob/master/Copyright) binaries.
