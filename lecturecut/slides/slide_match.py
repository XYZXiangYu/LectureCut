"""Match original-clock video frames to arbitrary PDF pages, including revisits."""

from __future__ import annotations

import subprocess
import tempfile
from collections import deque
from dataclasses import dataclass

import cv2 as cv
import numpy as np

from lecturecut.gemini.gemini_keys import media_environment
from lecturecut.media import NO_WINDOW, sha256
from lecturecut.slides.slides import Page, Visit, render_page

# Use the same letterboxed coordinate system for area selection and analysis.
WIDTH, HEIGHT, RATE = 768, 432, 4
SCALE = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:flags=area,"
         f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2")
SIZE = (384, 288)
LOOK_AHEAD = 20  # seconds of uncertain frames retained for progressive reveals


def video_frames(video, stream, *, still=None):
    """Stream constant-time samples. FFmpeg decodes through keyframes and VFR gaps."""
    args = ["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "6"]
    if still is not None:
        args += ["-ss", str(max(0, still))]
    args += ["-i", str(video), "-map", f"0:{stream}", "-an", "-sn"]
    if still is None:
        args += ["-vf", f"fps={RATE}:start_time=0:round=up,{SCALE}"]
    else:
        args += ["-vf", SCALE, "-frames:v", "1"]
    args += ["-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]
    with tempfile.TemporaryFile() as err, subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=err, creationflags=NO_WINDOW,
            env=media_environment()) as proc:
        try:
            while buf := proc.stdout.read(WIDTH * HEIGHT):
                if len(buf) != WIDTH * HEIGHT:
                    raise RuntimeError("Incomplete video frame.")
                yield np.frombuffer(buf, np.uint8).reshape((HEIGHT, WIDTH))
            if proc.wait():
                err.seek(0)
                raise RuntimeError(err.read().decode("utf-8", "replace")[-800:] or "Video decoding failed.")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _crop(frame, box):
    h, w = frame.shape
    x, y, r, b = [round(coord * side) for coord, side in zip(box, (w, h, w, h))]
    if r <= x or b <= y:
        raise ValueError("Select a larger presentation area.")
    return frame[y:b, x:r]


def _center(ratio):
    w = min(1., ratio * HEIGHT / WIDTH)
    h = min(1., WIDTH / (HEIGHT * ratio))
    return ((1.-w)/2, (1.-h)/2, (1.+w)/2, (1.+h)/2)


def _small(image):
    return cv.resize(image, SIZE, interpolation=cv.INTER_AREA)


def _signature(image):
    """Compare local contrast so that common white margins don't dominate."""
    thumb = cv.resize(image, (96, 72), interpolation=cv.INTER_AREA).astype(np.float32)
    detail = thumb - cv.GaussianBlur(thumb, (0, 0), 3)
    return cv.normalize(detail, None).ravel()


def _body_match(frame, page):
    """Verify fine detail away from common headers and logos. Tolerate a small pixel shift."""
    def detail(img):
        body = cv.resize(img[38:244, 18:-18], (192, 144), interpolation=cv.INTER_AREA).astype(np.float32)
        return body - cv.GaussianBlur(body, (0, 0), 1)

    return cv.minMaxLoc(cv.matchTemplate(detail(frame), detail(page)[3:-3, 3:-3], cv.TM_CCORR_NORMED))[1]


def _body_signature(image):
    # Exclude navigation bars and title strips that can dominate the full-page ranking.
    return _signature(image[76:260, 12:-12])


def _edges(image):
    """Ignore header, footer and differences in font weight or diagram shading."""
    lines = cv.Canny(image[65:255, 12:-12], 30, 65)
    return lines, cv.dilate(lines, None), cv.countNonZero(lines)


def _coverage(earlier, later):
    """Fraction of earlier contours still in place, allowing a one-pixel shift."""
    return cv.countNonZero(cv.bitwise_and(earlier[0], later[1])) / max(1, earlier[2])


def _revealed(earlier, later):
    # A blank, a title alone, or a replaced diagram is not evidence of a build.
    return (earlier[2] >= 180 and later[2] >= 1.15 * earlier[2]
            and _coverage(earlier, later) >= .94)


@dataclass(frozen=True)
class Match:
    page: Page | None
    score: float
    review: str = ""


class Index:
    """Search the whole collection on every change. No page order or starting page prior."""

    def __init__(self, folder, alignment, progress):
        self.pages, self.images = [], []
        self.crop = alignment.crop
        aspects = set()
        total = sum(d.last - d.first + 1 for d in alignment.decks)
        if not total:
            raise ValueError("Add at least one PDF to match.")
        for deck in alignment.decks:
            path = deck.verify(folder)
            for n in range(deck.first, deck.last + 1):
                progress(int(12 * len(self.pages)/total), f"Reading PDF pages  {len(self.pages)+1} / {total}")
                image = render_page(path, n, 768, gray=True)
                aspects.add(round(image.shape[1]/image.shape[0], 3))
                self.pages.append(Page(deck.id, n))
                self.images.append(_small(image))
        self.areas = [self.crop] if self.crop else [_center(a) for a in sorted(aspects | {1.778})]
        self.signatures = np.stack([_signature(p) for p in self.images])
        self.bodies = np.stack([_body_signature(p) for p in self.images])
        self.contours = {}
        self.transform = None
        self.features = None
        self.last_search = -100.
        self.last_query = None
        self.progress = progress

    def _rank(self, image):
        frame = _small(image)
        # One normalized dot product per page. Shortlist globally, then score at higher resolution.
        scores = cv.gemm(self.signatures, _signature(frame), 1, None, 0).ravel()
        return scores, frame

    def _locate(self, frame, percent):
        """For windowed/filmed presentations, recover the page rectangle from local features."""
        orb = cv.ORB_create(nfeatures=650, edgeThreshold=12, fastThreshold=12)
        points, desc = orb.detectAndCompute(frame, None)
        if desc is None or len(desc) < 12:
            return None
        if self.features is None:
            self.features = []
            for i, image in enumerate(self.images):
                if i % 10 == 0:
                    self.progress(percent, "Locating presentation area")
                kp, features = orb.detectAndCompute(image, None)
                if features is not None:
                    self.features.append((np.float32([p.pt for p in kp[:240]]), features[:240]))
            if self.features:
                self.matcher = cv.BFMatcher(cv.NORM_HAMMING)
                self.matcher.add([f[1] for f in self.features])
        if not self.features:
            return None
        groups = {}
        for match in self.matcher.match(desc):
            if match.distance < 58:
                groups.setdefault(match.imgIdx, []).append(match)
        best = 9
        transform = None
        for key in sorted(groups, key=lambda k: -len(groups[k]))[:6]:
            matches = groups[key]
            if len(matches) <= best:
                break
            pts = self.features[key][0]
            src = np.float32([points[m.queryIdx].pt for m in matches])
            dst = np.float32([pts[m.trainIdx] for m in matches])
            matrix, inliers = cv.findHomography(dst, src, cv.RANSAC, 3.)
            if matrix is None or inliers.sum() <= best:
                continue
            w, h = SIZE
            corners = cv.perspectiveTransform(np.float32([[[0, 0], [w, 0], [w, h], [0, h]]]), matrix)
            area = cv.contourArea(corners)
            if cv.isContourConvex(corners) and .09 < area / frame.size < 1.15:
                best = inliers.sum()
                transform = matrix
        return transform

    def _rectified(self, frame):
        image = cv.warpPerspective(frame, self.transform, SIZE,
                                   flags=cv.INTER_LINEAR | cv.WARP_INVERSE_MAP)
        return self._rank(image)

    def match(self, frame, t=0., previous=None, percent=12):
        scores, image = max((self._rank(_crop(frame, box)) for box in self.areas),
                            key=lambda pair: pair[0].max())
        if not self.crop and scores.max() < .75:
            if self.transform is not None:
                alt, raster = self._rectified(frame)
                if alt.max() > scores.max():
                    scores, image = alt, raster
            query = _signature(frame)
            changed = self.last_query is None or query @ self.last_query < .88
            if scores.max() < .65 and changed and t - self.last_search >= .5:
                self.last_search, self.last_query = t, query
                found = self._locate(frame, percent)
                if found is not None:
                    self.transform = found
                    alt, raster = self._rectified(frame)
                    if alt.max() > scores.max():
                        scores, image = alt, raster
        self.last_image = image
        order = np.argsort(-scores, kind="stable")
        i = order[0]
        if scores[i] < .38:
            return Match(None, 0., "No clear slide")
        reason = ""
        if len(order) > 1 and scores[i] - scores[order[1]] < .22:
            i, reason = self._compare(image, scores, order, previous)
        detail = _body_match(image, self.images[i])
        if detail < .33 and reason != "Partial build":
            # A shared template can put the correct slide outside _compare's shortlist.
            # Require a decisive fine-detail win before overriding the full-page result.
            body = cv.gemm(self.bodies, _body_signature(image), 1, None, 0).ravel()
            candidates = set(np.argsort(-body, kind="stable")[:5]) | {order[0], i}
            ranked = sorted(((_body_match(image, self.images[j]) if j != i else detail, j)
                             for j in candidates), reverse=True)
            strength, j = ranked[0]
            if (j != i and scores[j] >= .38 and strength >= .42
                    and strength - ranked[1][0] >= .12):
                i, detail, reason = j, strength, "Body match"
        score = round(float(np.clip(scores[i], 0, 1)), 4)
        if reason != "Partial build" and (reason == "Similar pages" or detail < .44 or score < .67):
            diagram = self._diagram_match(image, scores, order)
            if diagram is not None:
                return diagram
        if score < .76 and detail < .33:
            partial = self._opening_build(image, scores)
            if partial:
                return partial
            return Match(None, 0., "No clear slide")
        return Match(self.pages[i], score, reason or ("Weak match" if score < .67 or detail < .44 else ""))

    def _diagram_match(self, image, scores, order):
        """Find a reliable later anchor even when the PDF draws outlines instead of fills."""
        frame = _edges(image)
        if frame[2] < 180:
            return None
        ranked = []
        for j in order[:24]:
            if scores[j] < max(.45, scores[order[0]] - .22):
                break
            if j not in self.contours:
                self.contours[j] = _edges(self.images[j])
            page = self.contours[j]
            similarity = min(_coverage(frame, page), _coverage(page, frame))
            ranked.append((similarity, j))
        ranked.sort(reverse=True)
        if ranked and ranked[0][0] >= .89 and (len(ranked) == 1 or ranked[0][0]-ranked[1][0] >= .09):
            j = ranked[0][1]
            return Match(self.pages[j], round(float(scores[j]), 4), "Diagram match")
        return None

    def _opening_build(self, image, scores):
        """Check the revealed lines when most of a light slide is still blank."""
        ink = image[60:250, 18:-18] < 165
        rows = np.flatnonzero(ink.sum(axis=1) > 4)
        if len(rows) < 5 or rows[-1] > 80 or ink.sum() < 150:
            return None
        end = 60 + int(rows[-1]) + 3
        def prefix(page):
            return _signature(page[54:end, 18:-18])
        query = prefix(image)
        # Compare against every deck, so a repeated heading cannot win by itself.
        similarities = np.array([prefix(page) @ query for page in self.images])
        j = int(similarities.argmax())
        if (scores[j] >= .45 and similarities[j] >= .75
                and (len(similarities) == 1 or similarities[j] - np.partition(similarities, -2)[-2] >= .18)
                and np.count_nonzero(self.images[j][end:250, 18:-18] < 165) > 150):
            return Match(self.pages[j], round(float(scores[j]), 4), "Partial build")
        return None

    def _compare(self, image, scores, order, previous):
        """Resolve builds by measuring only the regions that differ between the pages."""
        best = order[0]
        reason = ""
        # A long run of near-duplicates can span multiple decks. Keep every
        # visually competitive candidate, including the last occurrence in a tie.
        for other in order[1:]:
            if scores[order[0]] - scores[other] > .22:
                break
            a, b = self.images[best], self.images[other]
            diff = cv.absdiff(a, b)
            mask = cv.threshold(diff, 36, 255, cv.THRESH_BINARY)[1]
            if cv.countNonZero(mask) < 12:
                if self.pages[other] == previous:
                    best = other
                reason = "Similar pages"
                continue
            scale = cv.mean(diff, mask=mask)[0]
            err_a, err_b = cv.absdiff(a, image), cv.absdiff(b, image)
            loss_a = cv.mean(err_a, mask=mask)[0]
            loss_b = cv.mean(err_b, mask=mask)[0]
            margin = (loss_b - loss_a) / scale
            # A PDF sometimes combines several animated overlays on one page.
            # Look for coherent patches of the next page within the previous one.
            p, q = self.pages[best], self.pages[other]
            if (other == order[1] and p.deck == q.deck and q.number == p.number+1
                    and scores[other] > .55 and loss_a > .15 * scale
                    and loss_b > .15 * scale and loss_a+loss_b < 1.24 * scale):
                def tiles(error):
                    return cv.resize(cv.bitwise_and(error, mask), (16, 12), interpolation=cv.INTER_AREA)
                diff_tiles = tiles(diff)
                present = (diff_tiles >= 6) & (tiles(err_b) < .33 * diff_tiles)
                retained = (diff_tiles >= 6) & (tiles(err_a) < .33 * diff_tiles)
                if present.sum() >= 3 and retained.sum() >= 3:
                    return other, "Partial build"
            if abs(margin) < .15:
                reason = "Similar pages"
                if self.pages[other] == previous:
                    best = other
            elif margin < 0:
                best = other
        return best, reason


def detect(index, frames, duration, progress):
    """Reject single-sample flicker but keep short, genuine back-and-forth visits."""
    visits = []
    anchor = None
    last = -100.
    current = pending = None
    uncertain = deque(maxlen=LOOK_AHEAD * RATE + 2)

    def finish(end):
        reason = current.review or ("Brief visit" if end - start < 2 else "")
        visits.append(Visit(start, end, current.page, current.score, reason))

    for i, frame in enumerate(frames):
        t = i / RATE
        if t >= duration:
            break
        percent = 12 + int(87 * t/duration)
        if i % RATE == 0:
            progress(percent, "Matching video to PDF pages")
        view = _crop(frame, index.crop) if index.crop else frame
        if anchor is not None and pending is None and t - last < 2:
            delta = cv.absdiff(view, anchor)
            # A single added symbol may be the only change in a sequence.
            if cv.countNonZero(cv.threshold(delta, 35, 255, cv.THRESH_BINARY)[1]) < view.size * .00015:
                continue
        anchor, last = view, t
        hit = index.match(frame, t, current.page if current else None, percent)
        if hit.review in ("No clear slide", "Weak match", "Similar pages") and hit.score < .9:
            uncertain.append((t, _edges(index.last_image)))
        elif current is None or hit.page == current.page:
            # A reliable match inside a visit protects that visit from backfilling.
            uncertain.clear()
        if current is None:
            current, start = hit, 0.
        elif hit.page == current.page:
            pending = None
            if hit.score > current.score:
                current = hit
        elif pending and pending.page == hit.page:
            boundary = t - 1/RATE
            finish(boundary)
            reliable = ("", "Diagram match", "Body match")
            if (hit.page and hit.review in reliable and pending.review in reliable
                    and boundary-start <= LOOK_AHEAD and uncertain and uncertain[0][0] == start):
                # The two consecutive matches confirm the later page. Require every
                # sampled build in the earlier visit to be a subset of that image.
                later = _edges(index.last_image)
                if all(_revealed(edges, later) for _, edges in uncertain):
                    visits[-1] = Visit(start, boundary, hit.page, hit.score, "Look-ahead build")
            while uncertain and uncertain[0][0] < boundary:
                uncertain.popleft()
            current, start, pending = max(hit, pending, key=lambda m: m.score), boundary, None
        else:
            pending = hit
    if current is None:
        raise ValueError("No frames could be decoded from the recording.")
    # The source clock includes any audio after the last decoded video frame.
    video_end = (i + 1) / RATE
    if duration - video_end > 1 / RATE:
        finish(video_end)
        visits.append(Visit(video_end, duration, None, review="No video frames"))
    else:
        finish(duration)
    return visits


def scan(video, stream, track, progress=lambda percent, message: None):
    alignment = track.alignment
    progress(0, "Checking original video")
    if sha256(video) != track.video_id:
        raise ValueError("Video changed. Reopen the matching project.")
    index = Index(track.folder, alignment, progress)
    frames = video_frames(video, stream)
    try:
        visits = detect(index, frames, track.duration, progress)
    finally:
        frames.close()
    progress(99, "Restoring confirmed slides")
    if sha256(video) != track.video_id:
        raise ValueError("Video changed during matching. Reopen the matching project.")
    for deck in alignment.decks:
        deck.verify(track.folder)
    result = alignment.matched(visits)
    result.validate(track.duration)
    progress(100, "Slide matching complete")
    return result
