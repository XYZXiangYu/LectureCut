"""Resumable slide annotations. Store model prose and citations apart from the source."""

from __future__ import annotations

import json
from pathlib import Path

from media import save_json, sha256
from note_sources import check_sources, compact, open_track, pack, prepare
from note_tasks import Task, VERSION, apply_changes, validate_rows


class Notebook:
    def __init__(self, track):
        self.track = track
        self.path = track.folder / "annotations.json"
        self.packets = prepare(track)
        check_sources(track, self.packets)
        self.groups = pack(self.packets)
        self.source_ids = (track.digest, track.slides.digest)
        self.saved = sha256(self.path) if self.path.is_file() else None
        self.data = dict(version=VERSION, video_sha256=track.slides.video_id, pages={}, requests=[])
        if self.saved:
            contents = json.loads(self.path.read_text(encoding="utf-8"))
            if contents.get("version") != VERSION or contents.get("video_sha256") != track.slides.video_id:
                raise ValueError("These annotations belong to a different recording or format.")
            self.data = contents
            for p in self.packets:
                if item := self.entry(p):
                    if item["ranges"] != p.snapshot(track)["ranges"]:
                        raise ValueError(f"Invalid source references on {p.name}.")
                    item["draft"] = validate_rows(p, item["draft"])
                    if "changes" in item:
                        item["changes"] = validate_rows(p, item["changes"], audit=True)
                        apply_changes(p, item["draft"], item["changes"])

    def entry(self, packet):
        item = self.data["pages"].get(packet.name)
        if item and item["signature"] == packet.key:
            return item

    def plan(self, *, single=False, large=False, images=True):
        """Keep chat prompts manageable or fit a whole lecture in one Gemini request."""
        if single:
            return [(p,) for p in self.packets]
        if not large:
            return self.groups
        from note_api import GEMINI_INPUT_LIMIT, IMAGE_RESERVE
        groups, current = [], []
        size = words = passages = 0
        for p in self.packets:
            # Reserve bytes for the prompt, existing drafts, schema and image labels.
            # The exact request is checked again by the quota ledger before upload.
            entry = self.entry(p)
            draft = compact(entry["draft"]) if entry else ""
            amount = len((p.prompt + draft).encode("utf-8")) + 128
            if images and p.page:
                amount += IMAGE_RESERVE
            if current and (size + amount > GEMINI_INPUT_LIMIT - 8500 or
                            words + p.words > 16000 or passages + len(p.indices) > 1600):
                groups.append(tuple(current))
                current = []
                size = words = passages = 0
            current.append(p)
            size += amount
            words += p.words
            passages += len(p.indices)
        if current:
            groups.append(tuple(current))
        return groups

    def tasks(self, single=False, *, groups=None):
        """Changing the group size never discards successfully imported pages."""
        if groups is None:
            groups = self.plan(single=single)
        for group in groups:
            pending = tuple(p for p in group if self.entry(p) is None)
            if pending:
                yield Task(pending)
        for group in groups:
            pending = tuple(p for p in group if self.entry(p) is not None and "changes" not in self.entry(p))
            if pending:
                yield Task(pending, {p.name: self.entry(p)["draft"] for p in pending})

    def remaining(self, groups=None):
        groups = self.groups if groups is None else groups
        drafts = sum(any(self.entry(p) is None for p in group) for group in groups)
        reviews = sum(any("changes" not in (self.entry(p) or {}) for p in group) for group in groups)
        return drafts, reviews

    def check(self, task):
        if (self.track.digest, self.track.slides.digest) != self.source_ids:
            raise ValueError("The matched transcript changed. Reopen notes.")
        if (sha256(self.path) if self.path.exists() else None) != self.saved:
            raise ValueError("Annotations changed in another window. Reopen notes.")
        current = {p.name: p for p in self.packets}
        expected = list(self.tasks(groups=[task.packets]))
        if (len(task.names) != len(set(task.names)) or
                any(current.get(p.name) != p for p in task.packets) or
                not any(t.id == task.id for t in expected)):
            raise ValueError("This batch has been updated. Reopen notes.")
        return check_sources(self.track, task.packets)

    def accept(self, task, text, receipt=None):
        grouped = task.parse(text)
        self.check(task)
        pages = dict(self.data["pages"])
        for p in task.packets:
            if task.audit:
                pages[p.name] = dict(pages[p.name], changes=grouped[p.name], audit_id=task.id)
            else:
                pages[p.name] = dict(p.snapshot(self.track), draft=grouped[p.name], draft_id=task.id)
        info = dict(task=task.id, stage=task.stage, pages=task.names, **(receipt or {"provider": "manual"}))
        updated = dict(self.data, pages=pages, requests=[*self.data["requests"], info],
                       words_sha256=self.track.words_id, timing=self.track.timing,
                       active=[p.name for p in self.packets if pages.get(p.name, {}).get("signature") == p.key])
        save_json(self.path, updated)
        self.saved = sha256(self.path)
        self.data = updated

    def run(self, api, limit=14, *, progress=print, cancelled=lambda: False, drafts_only=False):
        """No provider fallbacks. Each successful response commits before the next request."""
        if not 1 <= limit <= 100:
            raise ValueError("Choose a request limit from 1 to 100.")

        def ensure_active():
            if cancelled():
                raise InterruptedError("Stopped. Saved batches are available when you resume.")

        for i in range(limit):
            groups = self.plan(large=api.large, images=api.images)
            task = next(self.tasks(groups=groups), None)
            if not task or (drafts_only and task.audit):
                break
            ensure_active()
            paths = self.check(task)
            progress(f"Request {i+1} of at most {limit}  ·  {task.label}")

            def before_send():
                ensure_active()
                self.check(task)

            text, receipt = api.call(task, paths, before_send=before_send)
            try:
                self.accept(task, text, receipt)
            except ValueError as exc:
                # A usable response must be recoverable without spending another request.
                recovery = self.path.with_name(f"notes-reply-{task.id}.txt")
                recovery.write_text(text, encoding="utf-8")
                raise ValueError(f"{exc} Review {recovery.name} and paste a corrected reply.") from None
            progress(f"Saved {task.label}  ·  {receipt['input_tokens']:,} input tokens")
            ensure_active()

    def rows(self, packet, *, draft=False):
        item = self.entry(packet) or {}
        changes = [] if draft else item.get("changes", [])
        return apply_changes(packet, item.get("draft", []), changes)

    def sources(self, packet, row):
        for i in packet.indices[row["first"]-1:row["last"]]:
            yield self.track.alignment.passages[i]

    def coverage(self, *, draft=False):
        """Citations and fallback are separate from semantic accuracy."""
        counts = dict(passages=0, words=0, cited=0, missing=0, cited_words=0,
                      review=0, corrections=0, notes=0, audited=0, uncertain=0)
        for p in self.packets:
            if "changes" in (self.entry(p) or {}):
                counts["audited"] += 1
            for row in self.rows(p, draft=draft):
                missing = row["kind"] == "missing"
                counts["notes"] += not missing
                counts["corrections"] += "reason" in row
                for source in self.sources(p, row):
                    counts["passages"] += 1
                    counts["words"] += source.end-source.start
                    counts["review"] += source.review
                    counts["uncertain"] += row["kind"] == "uncertain"
                    counts["missing"] += missing
                    if not missing:
                        counts["cited"] += 1
                        counts["cited_words"] += source.end-source.start
        if counts["words"] != len(self.track.words) or counts["passages"] != len(self.track.alignment.passages):
            raise ValueError("Word coverage check failed.")
        return counts

    def page_sections(self, p, *, include_original=False):
        """Keep each rendered note together with the source citation used for navigation."""
        heading = p.name + "   " + ("General discussion" if p.page is None else f"PDF page {p.page.number}")
        item = self.entry(p) or {}
        status = "Audit received" if "changes" in item else "Draft" if item else "Awaiting notes"
        yield None, heading + "\n" + status
        for row in self.rows(p):
            sources = list(self.sources(p, row))
            spans = []
            prior = None
            for source in sources:
                a, b = self.track.times(source)
                if prior == source.start:
                    spans[-1][1] = max(spans[-1][1], b)
                else:
                    spans.append([a, b])
                prior = source.end
            times = "  /  ".join(f"{stamp(a)} – {stamp(b)}" for a, b in spans)
            labels = [row["kind"]]
            if any(s.review for s in sources):
                labels.append("check slide")
            if row["anchor"] != "PAGE":
                labels.append(row["anchor"])
            if "reason" in row:
                labels.append("revised")
            rows = [times + "   ·   " + "   ·   ".join(labels)]
            if row["kind"] != "missing":
                rows.extend([row["title"], row["body"]])
            if "reason" in row:
                rows.append("Review · " + row["reason"])
            if include_original or row["kind"] in ("missing", "uncertain", "filler", "repeat"):
                rows.append("Original speech")
                for source in sources:
                    rows.append(f"[{stamp(self.track.times(source)[0])}] {self.track.text(source)}")
            yield row, "\n".join(rows)

    def page_text(self, p, *, include_original=False):
        return "\n\n".join(part for _, part in self.page_sections(p, include_original=include_original))


def stamp(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return (f"{h}:" if h else "") + f"{m:02}:{s:02}"


def main():
    import argparse
    import sys

    from gemini_keys import configured_key
    from note_api import NoteAPI

    parser = argparse.ArgumentParser(description="Review, generate or verify slide notes.")
    parser.add_argument("project", type=Path, help="LectureCut project.json or timeline.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prompt", action="store_true", help="Print the next batch prompt for a chat assistant")
    mode.add_argument("--reply", type=Path, help="Validate and import a saved JSON or text reply")
    mode.add_argument("--show", action="store_true", help="Print page notes with all original speech")
    mode.add_argument("--provider", choices=("gemini", "claude", "openai"))
    parser.add_argument("--allow-upload", action="store_true", help="Send this lecture to the chosen API (may cost money)")
    parser.add_argument("--model", default="", help="Compatible Claude or OpenAI model ID")
    parser.add_argument("--review-model", default="", help="Optional second model ID from the same provider")
    parser.add_argument("--max-calls", type=int, default=14)
    parser.add_argument("--text-only", action="store_true", help="Exclude PDF page images from API requests")
    sizes = parser.add_mutually_exclusive_group()
    sizes.add_argument("--single", action="store_true", help="Use one page at a time for --prompt or --reply")
    sizes.add_argument("--large", action="store_true", help="Combine pages into larger Gemini or chat prompts")
    parser.add_argument("--drafts-only", action="store_true", help="Pause before the independent review pass")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.large and args.provider not in (None, "gemini"):
        parser.error("--large is available for Gemini and manual prompts.")
    if args.single and args.provider:
        parser.error("--single is available for manual prompts.")
    if args.provider and not args.allow_upload:
        parser.error("Use --allow-upload to send transcript text, draft notes and selected PDF content.")
    try:
        book = Notebook(open_track(args.project))
        options = dict(large=args.large, single=args.single, images=not args.text_only)
        task = next(book.tasks(groups=book.plan(**options)), None)
        if args.show:
            for p in book.packets:
                print(book.page_text(p, include_original=True), end="\n\n")
            return
        if args.prompt or args.reply:
            if task is None:
                parser.error("All batches have been reviewed.")
            if args.prompt:
                print(task.prompt())
                return
            book.accept(task, args.reply.read_text(encoding="utf-8-sig"))
        if args.provider and task:
            key, _ = configured_key(args.provider)
            api = NoteAPI(args.provider, key, model=args.model, review_model=args.review_model,
                          images=not args.text_only, large=args.large)
            book.run(api, args.max_calls, drafts_only=args.drafts_only, progress=lambda s: print(s, flush=True))
        print("Draft and audit batches remaining", *book.remaining(book.plan(**options)))
        print(json.dumps(book.coverage(), indent=2))
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
