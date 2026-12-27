# Lecture Cut privacy and sharing

Lecture Cut runs on your computer. The maintainer receives no telemetry, keys, recordings or transcripts from the app. Lecture Cut does not sell data or use advertising. Installation downloads software from package repositories and GitHub. Opening a help link sends your browser to the named site.

## Local editing

**Match slides** decodes the video and renders PDF pages locally. It uses no cloud service or API key. A slide project links the original inputs in place. The file `slide_alignment.json` beside the project records video and PDF checksums, PDF paths and page ranges, an optional presentation area, time intervals, scores and corrections. It contains no rendered page images or video frames. Keep it private along with the project.

**Explanations** matches the original transcript to slides locally, including speech removed from an edit. PDF text is cached in memory. The file `explanations.json` in the project folder contains word ranges, page assignments, related pages, review decisions, source checksums and the path of any linked transcript. It references the original words. Keep the sources and both alignment files together when backing up the project. Choosing **Copy text** places the selected page transcript on the system clipboard.

After setup, you can import a matching saved transcript and choose **Silence only** or **Use saved scores**. Detection, review, threshold changes, playback and export work locally. These actions require no Gemini key. Starting a new cloud job is a separate choice.

The desktop player stores the full path of the last successfully opened timeline in your local user settings. Opening another project replaces that path. The player also keeps a separate playback position for each project in the same settings, keyed by a hash of the timeline path and recording checksum. Moving or renaming the timeline starts a new position history. Positions stay on this computer and are excluded from timeline files and exports.

Your project may contain the original path and checksum, full transcript (including deleted speech), speaker labels, timestamps, interaction IDs, model responses, scores, subtitles, a timeline and rendered video. The editor uses temporary audio files. Interrupted jobs may leave partial files. A separate local usage database holds request timing and quota counters. Protect these files and any backups or synced copies. Delete them locally when no longer needed. Removing a cut from playback does not erase the underlying content.

New desktop projects move the original video into the project folder by default. Check whether that folder is shared or synced before processing. Uncheck **Move the original video** to keep it at its current location. Back up the recording before deleting a project folder.

**Transcribe** saves the complete recording's text and captions locally. **Create edit** reuses the saved transcription and preserves those originals. **Copy full transcript** places all speech on the system clipboard, including passages hidden by search or removed from the edit. Check clipboard history and sync settings before copying sensitive material.

## Slide notes

The local reader and prompt preview make no API requests. The project file `annotations.json` contains generated notes, citations, PDF text targets, review history and request metadata. Invalid API replies can be saved as `notes-reply-*.txt`. Protect these files and any copies. Keep your original transcript and linked PDFs with the project.

**Copy prompt** puts the selected original speech, surrounding context, PDF text, target labels and any drafts under review on the system clipboard. Speaker IDs are replaced with anonymous labels. The actual words may still identify people. No images or credentials are added. Pasting into an external chat shares this information with that service. Check clipboard history, sync and that service's data policies.

**Use an API** sends the selected material directly to the chosen provider and optionally includes images of the matched pages. No recording or complete PDF file is sent by this feature. Only share material you are allowed to upload, including cut passages. Provider retention and billing rules apply. See [Google](https://ai.google.dev/gemini-api/terms), [Anthropic](https://privacy.claude.com/) and [OpenAI](https://developers.openai.com/api/docs/guides/your-data).

Use the selected provider's **API key…** button to clear or forget a key. The player checks a session override, the provider's environment variable, an optional Windows credential and then the plaintext project `.env`. Claude uses `ANTHROPIC_API_KEY` and `LectureCut/Anthropic`. OpenAI uses `OPENAI_API_KEY` and `LectureCut/OpenAI`. The CLI uses the environment and `.env` only. These keys are excluded from project settings and media subprocess environments.

## Optional Google Gemini requests

Only send material you have the right to process and share with Google. Check university policy and permissions for the lecturer, participants, slides and voices. Permission to record a class may be narrower than permission to upload it or distribute a transcript. See the [Google APIs terms](https://developers.google.com/terms#b_submission_of_content).

- **Transcription** sends audio to Google's Files and Interactions APIs with your key, model settings and optional language or speaker settings. The desktop workflow extracts mono audio. The standalone CLI can upload an audio-only file directly, including any embedded tags. Use a sanitized audio copy if those details are private.
- **Scoring** sends transcript passages, neighboring text and editing instructions to Google. Cached scores allow later changes to the threshold offline.
- **Retention** — The app attempts to delete each uploaded file after transcription, including on processing failures. Unremoved [Files API uploads](https://aistudio.google.com/docs/files) expire after 48 hours. Background transcription requires a [stored interaction](https://aistudio.google.com/docs/interactions-overview#data-storage-retention). Removing a file, local project or key does not delete the interaction. A submitted job may finish and incur charges even after cancellation.
- **Google's handling** — Under [unpaid data terms](https://aistudio.google.com/docs/terms#data-use-unpaid), Google can use inputs and outputs for improvement and human review. Keep personal, sensitive and confidential information out of those requests. [Paid data terms](https://aistudio.google.com/docs/terms#data-use-paid) exclude product improvement by default but allow limited logging. They also apply to unpaid quota in the EEA, UK and Switzerland. This regional data rule is separate from the paid-service requirement for offering clients.

## Keeping your key private

Use a dedicated [Gemini API key](https://aistudio.google.com/docs/api-key#security) restricted to the Generative Language API. Monitor quota and billing. Never share keys, include a developer key in a release or paste a key into a bug report. Revoke a leaked key immediately in [AI Studio](https://aistudio.google.com/apikey). Clearing a local key does not revoke it.

The player uses a session key first, then `GEMINI_API_KEY` from the environment, then its optional saved Windows credential, then `.env` beside the code. The CLI uses the environment and `.env` only. A pasted key stays in the player process unless you opt into saving it. The app passes the chosen key to the Google SDK separately from project settings. It removes Google API key variables from FFmpeg and ffprobe environments. Clear clipboard history after pasting sensitive values.

- Use **Ctrl+K** to clear a session key or forget a saved key. Closing the player discards the session key. A running job can retain its copy until it finishes.
- Other processes running as your Windows user may read [saved credentials](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw). The saved entry is `LectureCut/GeminiDeveloperAPI` under Windows Credentials. You can remove it there even when an environment variable overrides it.
- [Windows environment variables](https://learn.microsoft.com/en-us/windows/win32/procthread/environment-variables) normally pass to child processes. Prefer a temporary shell setting over a permanent user variable. The app leaves existing variables and plaintext `.env` files alone. Remove those separately to stop using them.

## Before distributing the project

[Gemini's terms](https://aistudio.google.com/docs/terms#use-restrictions) cover developers using the service for professional or business purposes and exclude consumer use. Users must be 18 or older. Clients directed at or likely to be accessed by minors are excluded. Use is restricted to [supported regions](https://aistudio.google.com/docs/available-regions). Offering an API client to users in the EEA, UK or Switzerland requires paid services. The terms do not state an exemption for publishing source code or using individual keys.

For ordinary student study, distribute an offline-only edition unless Google confirms eligibility. This source still includes optional cloud features. Review institutional requirements before making those available. Publish a privacy notice matching your actual deployment.

Share reviewed source files only. A `.gitignore` file cannot protect files already committed or a ZIP of your working directory. Check staged files and history, preserve the [LectureCut license](LICENSE) and review dependency licenses, especially if distributing [FFmpeg](https://ffmpeg.org/legal.html), [Qt](https://doc.qt.io/qtforpython-6/licenses.html) or [mpv](https://github.com/mpv-player/mpv/blob/master/Copyright) binaries.
