# Lecture Cut beta handoff

The beta branch starts from main at `e92d004`. It includes the slide matching work, transcript alignment and the first three steps of generating study notes. Keep the existing editor and transcription workflows working. No user recordings, decks, transcripts, generated notes, responses, local databases or credentials belong in the repository.

## Try it

Run `setup_player.ps1` on Windows x64, then launch `Lecture Cut.cmd`. For an existing transcribed video, open its project, add PDFs under **Slides** and choose **Match video**. Review uncertain visits. Choose **Explanations → Match transcript** and check any questionable transitions before opening **Slide notes**.

**Copy & paste** works without credentials. Copy one prompt, paste the complete reply, check the preview and save. Repeat for the review. The API tab offers Gemini or a user's own Claude or OpenAI key. Upload and possible costs always need a separate action. The service and account have to be eligible. A chat subscription does not provide API credits. See [the guide](GUIDE.md) and [privacy notes](PRIVACY.md).

## Code map

- `slides.py`, `slide_match.py`, `slide_setup.py` and `slide_panel.py` handle visual matches, multiple PDFs, restricted page intervals, revisits and hand corrections. `slide_alignment.json` describes what was on screen.
- `explanations.py`, `explanation_match.py` and `explanation_panel.py` match speech to the page being discussed. Each source word belongs to one primary assignment or general discussion. Secondary page links do not duplicate words. `explanations.json` preserves this mapping.
- **4A** in `note_sources.py` and `slides.py` gathers assigned passages, page text, image and text targets, plus surrounding context. Page coordinates run from 0 to 1000 from the top left. The original, uncut transcript remains authoritative.
- **4B** in `note_tasks.py` and `annotations.py` maps each generated note to inclusive passage numbers in its own packet. Saved source ranges are zero-based, half-open word indices. Uncovered passages remain visible with the original wording.
- **4C** reviews the draft in a separate request. A replacement must match an entire range. Lecture Cut validates the response, keeps the earlier draft and records each reason in `annotations.json`. A malformed reply cannot replace saved work. A reply that cannot be imported from the API can be recovered from `notes-reply-*.txt`.
- `note_dialog.py` contains the keyless workflow, API consent, stop and resume controls and the page reader. `note_api.py`, `decision_limits.py`, `gemini_keys.py` and `key_dialog.py` handle requests, per-model counters and credential isolation. No silent retries or provider changes.

## Reproduce the checks

Use the repository's virtual environment. The automated tests use synthetic fixtures and mocked API calls.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe annotations.py "path\to\project.json"
```

The last command checks a matched project offline. Use `--show` for timestamped sources or `--prompt` for a manual batch. Keep these outputs private. Inspect the remaining counts before running a live job. Never delete the quota databases to retry.

## Private evaluation on one lecture

On the local test machine, `build/slides/test_LectureCut` holds the matched copy. The launcher is `build/slides/Open matched lecture.cmd`. The eleven supplied project files and linked PDF were byte-identical to their source files when checked. These files are intentionally absent from the branch.

The baseline used the 31 discussed pages of a 162-page deck, with 9,225 transcript words and 868 assigned passages. Six Helium drafts consumed 61,846 input and 13,070 output tokens. Six completed Hydrogen reviews consumed 73,369 input and 619 output tokens. A temporary HTTP 503 counted as an additional Hydrogen attempt. Resuming picked up the unsaved group. These counts come from provider responses and the local quota ledgers.

- 118 notes covered all 868 passages. Seventy-one had a suggested PDF location and 47 applied to a page. A stored citation proves source coverage only.
- An assistant-prepared checklist of 111 details was fixed before generation. The same assistant rated 108 full and three partial on the assigned page. Pages 39 and 41 needed a clearer observation contrast and the no-independence case. Page 49 interpreted a noisy complexity class too confidently. This is a one-lecture spot check, with no independent human gold standard.
- The second pass removed one slide-only inference from an unfinished remark on page 46. It left a next-week exercise tagged as an exam on page 52. Forty passage assignments still carry review flags, including a disputed transition from page 62 to 63. Transcription accuracy was not remeasured.
- The comparison used four Codex subagents with the same six text-only excerpts, then independent reviewers on 12 planted errors and nine controls. Terra corrected all 12 on its first try with no extra edits. Sol and Astra also corrected all 12 and each edited six controls. Luna's draft dropped one self-correction and its review needed two repair prompts before it passed and fixed all 12. This is a small trial. No paid OpenAI or Anthropic call was made.

## Whole-lecture comparison

The follow-up used the same 31 page images and all 868 passages in one Helium request, then one Hydrogen review. The draft used 56,857 input and 9,714 output tokens. Review used 64,694 input and 223 output tokens, proposing no replacements. Both runs together used seven Helium and eight Hydrogen attempts, including the failed baseline request. The 250,000 input tokens per minute are a throughput allowance, separate from the [Helium context window](https://aistudio.google.com/docs/models/gemini-helium) and [Hydrogen context window](https://aistudio.google.com/docs/models/gemini-4-hydrogen).

The 73 notes cited all 9,225 words. On the same checklist I rated 100 details full, ten partial and one missing. The larger pass lost the right-to-left self-correction and a separate subtree example on page 52. It omitted a worked action example on page 57. Retain the smaller default batches for fidelity. **Combine pages** or `--large` offers the lower-call option. Keep lectures separate to avoid cross-lecture references and simplify retries.

Local files under `build/slides` include `Study notes.html`, `Note checks.csv`, `Transcript with notes.txt`, `Whole lecture notes.txt` and the separate `whole_LectureCut` project. The complete suite passed 112 tests. A desktop replay imported all 12 baseline responses, rejected malformed replies and resumed after reopening. Headless Chrome checked all 868 displayed passages and loaded the local recording metadata.

## Handoff priorities

1. Investigate targeted review of self-corrections, conditional statements and worked examples. Test whether a focused extra pass can recover those details while keeping the request count low.
2. Repeat on another lecture with multiple PDFs, math, returns, ambiguous speech and a second language. Include an independent human assessment of omissions and PDF targets.
3. Exercise Claude and OpenAI with authorized test accounts before claiming live support. Their request formats are covered by mocked tests. Recheck [provider pricing](https://developers.openai.com/api/docs/pricing) and [Gemini limits](https://ai.google.dev/gemini-api/docs/rate-limits) before publishing.
4. Editorial controls and a polished PDF export remain future work. Preserve source access, versioned corrections and separate coverage and meaning checks.
