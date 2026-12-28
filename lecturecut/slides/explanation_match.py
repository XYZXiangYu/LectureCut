"""Local word-to-page alignment using visual visits, slide vocabulary and discourse cues."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass

from lecturecut.gemini.decisions import sentences
from lecturecut.slides.explanations import Explanations, Passage, visible_pages, visual_id
from lecturecut.slides.slides import Page, at, page_text

# Cues are bonuses, never requirements. Other languages still use timing,
# the PDF text layer, lexical overlap, pauses and speaker changes.
_STOP = set("""
a an and are as at be been but by can could did do does for from had has have he here how i if in
is it its just let like me my no not now of oh ok okay on one or our so some than that the then there
these they this those to uh was we well were what when where which who will with would you your
un una uno e è il la lo gli i le che di del da per perché se in con nel dei non quindi qui come su
ci io nella questo questa sono abbiamo si al ad mi ma anche ora cioè
""".split())
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_TURN = re.compile(
    r"^(?:and |but |so |e |ma )?(?:now |here (?:is|are|we) |this is (?:a|the) |"
    r"with respect to |(?:as |like )in the previous |instead |however |let's |vediamo |ora |adesso )")
_OPEN = re.compile(
    r"^(?:(?:okay|ok|and|so|but|well|now|then|e|quindi) )*(?:let(?:'s| us| me) (?:just )?(?:go|move|turn|switch|look|show|start|see|tell)|"
    r"we (?:turn|move|go|start|switch|introduce)|(?:if you )*(?:(?:you|i|we) )?go (?:back|to)|"
    r"this (?:brings|leads|takes) us|what (?:happen|if|is|are)|how (?:do|can|would)|can we |"
    r"here (?:is|are)|(?:with respect to|as in the previous)|next (?:slide|topic|example)|"
    r"passiamo|vediamo|torniamo|andiamo|cosa succede|come si)|^then (?:you|when|we|let|i) ")
_RECALL = re.compile(
    r"\b(?:(?:we|i)(?:'ve| have| just)? (?:just |already )?(?:seen|discussed|covered|learned|shown|skipped)|"
    r"so far|that was|this was|to sum up|to summarize|in summary|all of (?:this|these)|"
    r"(?:this|that) is how (?:we|you|i)|abbiamo (?:visto|detto)|finora|riassumendo)\b")
_REFERENCE = re.compile(
    r"\b(?:previous|earlier|remember|go back|going back|compare|before|recall|precedent[ei]|ricordate|prima)\b")
_PAST = re.compile(
    r"\b(?:previous|earlier|remember|go back|going back|before|recall|precedent[ei]|ricordate|prima)\b")
_FILLER = re.compile(r"^(?:(?:okay|ok|yes|no|good|right|fine|yeah|uh|bene|sì|all right)\s*)+$")
_CLAUSE = re.compile(r"[,;:—–]$")


def _plain(text):
    words = re.sub(r"[^\w' ]+", " ", text.casefold().replace("’", "'")).split()
    return " ".join(word for word in words if word not in {"uh", "um", "eh"})


def _recap(u):
    # A trailing "that we saw before" within an introduction is only a reference.
    return _RECALL.search(" ".join(u.text.split()[:9]))


def _terms(text):
    tokens = []
    for token in _TOKEN.findall(text.casefold()):
        if token in _STOP or len(token) < 2:
            continue
        if len(token) > 4 and token.endswith("ies"):
            token = token[:-3] + "y"
        elif len(token) > 4 and token.endswith("s") and not token.endswith(("us", "ss", "is")):
            token = token[:-1]
        tokens.append(token)
    return set(tokens) | {a + " " + b for a, b in zip(tokens, tokens[1:]) if a != b}


@dataclass
class Unit:
    start: int
    end: int
    a: float
    b: float
    line: int
    text: str
    terms: set
    visible: tuple
    votes: Counter
    lock: Passage | None


def _breaks(words, visits):
    """Split only at word boundaries. A click alone never splits a sentence."""
    for line in sentences(words):
        start, end = line["word_start"], line["word_end"]
        for i in range(start+1, end):
            gap = words[i]["start"] - words[i-1]["end"]
            before = i - start
            punct = _CLAUSE.search(words[i-1]["text"])
            # Keep short lead-ins and dependent clauses with their conclusion.
            pause = gap >= 3 or (before >= 3 and end-i >= 3 and
                                 (gap >= 1.8 or (gap >= 1 and punct and before >= 10)))
            long = before >= 38 or (end-start > 32 and before >= 14 and punct and end-i >= 6)
            # A compound sentence can introduce a new subject in its second clause.
            if before >= 5 and end-i >= 4 and at(visits, words[i]["start"]-4) != at(visits, words[i]["start"]+4):
                tail = _plain(" ".join(w["text"] for w in words[i:min(i+6, end)]))
                if _TURN.match(tail) and _plain(words[i-1]["text"]) not in (
                        "that", "because", "whether", "if", "when", "since", "che", "se"):
                    pause = True
            if pause or long:
                yield start, i, line["word_start"]
                start = i
        yield start, end, line["word_start"]


def segment(words, visits, locks=()):
    """Preserve confirmed spans as single, indivisible states on a new pass."""
    edges, pinned = {}, {}
    for start, end, line in _breaks(words, visits):
        edges[start] = line
    edges[len(words)] = len(words)
    for p in locks:
        pinned[p.start] = p
        edges.setdefault(p.start, p.start)
        edges.setdefault(p.end, p.end)
    bounds = sorted(edges)
    skip = 0
    units = []
    for start, end in zip(bounds, bounds[1:]):
        if start < skip:
            continue
        lock = pinned.get(start)
        if lock:
            end = skip = lock.end
        part = words[start:end]
        text = " ".join(w["text"] for w in part)
        votes = Counter(at(visits, (w["start"]+w["end"])/2) for w in part)
        units.append(Unit(start, end, part[0]["start"], max(w["end"] for w in part),
                          edges[start], _plain(text), _terms(text),
                          visible_pages(words, visits, start, end), votes, lock))
    return units


class Topics:
    """Sparse IDF-weighted phrase retrieval across every eligible PDF page."""

    def __init__(self, documents, units, visits):
        self.index = defaultdict(dict)
        for page, text in documents.items():
            lines = text.strip().splitlines()
            title = _terms(lines[0]) if lines else set()
            for term in _terms(text):
                self.index[term][page] = 1.15 if term in title else 1.
        # Learn the lecturer's own terminology for image-heavy slides. Only use
        # recurring terms from the interior of a visit, away from its transitions.
        spoken = defaultdict(Counter)
        for u in units:
            v = visits[next(iter(u.votes))]
            if v.page and v.start + 15 < u.a and u.b < v.end - 15:
                spoken[v.page].update(u.terms)
        for page, counts in spoken.items():
            for term, n in counts.items():
                if n >= 2:
                    self.index[term].setdefault(page, .48)
        self.idf = {term: (1.35 if " " in term else 1.) *
                    math.log(1 + len(documents)/len(pages)) for term, pages in self.index.items()}

    def scores(self, terms):
        matches = Counter()
        for term in sorted(terms):
            for page, weight in self.index.get(term, {}).items():
                matches[page] += weight * self.idf[term]
        # Saturate isolated terms so one short common word cannot cause a jump.
        return {page: value / (value + 6.) for page, value in matches.items()}


def _navigation(visits, i):
    v = visits[i]
    detour = 0 < i < len(visits)-1 and visits[i-1].page == visits[i+1].page
    return (v.page is not None and not v.manual and
            (v.end-v.start < 2 or (detour and v.end-v.start < 3)))


def _transitions(units, visits, lexical):
    """Offer boundary evidence in either direction without changing visual time."""
    hints = {}
    stable = [v for i, v in enumerate(visits) if not _navigation(visits, i)]
    starts = [u.a for u in units]
    latest = []
    for u in units:
        latest.append(max(u.b, latest[-1] if latest else 0.))
    for left, right in zip(stable, stable[1:]):
        if not left.page or not right.page or left.page == right.page:
            continue
        t = right.start
        # Prefix maxima also handle speakers whose utterances overlap.
        first = bisect_left(latest, left.end-1.5)
        stop = bisect_left(starts, min(t+35, right.end))
        nearby = [i for i in range(first, stop) if units[i].b >= left.end-1.5 and units[i].b > left.start]
        for i in nearby:
            u = units[i]
            # A brief lead-in can end just before the click. Longer complete
            # statements need some overlap to move to the arriving page.
            lead = u.b-u.a < 4 and (i+1 == len(units) or units[i+1].a >= t)
            if u.a <= t + .25 and (u.b >= left.end-.25 or lead):
                if _OPEN.search(u.text):
                    hints[i] = (right.page, 3.2, "Introduces the next topic")
                elif _FILLER.fullmatch(u.text) or _recap(u):
                    hints[i] = (left.page, 2.8, "Finishes the previous thought")
        # A lecturer may turn the page, finish a recap, then ask a question
        # introducing the new topic. Keep the recap together up to that point.
        recap = next((i for i in nearby if t-2 <= units[i].a <= t+10 and _recap(units[i])), None)
        if recap is None:
            continue
        pivot = next((i for i in nearby if i > recap and _OPEN.search(units[i].text)
                      and not _recap(units[i])), None)
        if pivot is None:
            continue
        for i in nearby:
            u = units[i]
            if i >= pivot or u.a < t-1 or (i < recap and
                    (lexical[i].get(right.page, 0) > .3 or _OPEN.search(u.text))):
                continue
            if not _recap(u) and lexical[i].get(right.page, 0) > lexical[i].get(left.page, 0) + .5:
                break
            hints[i] = (left.page, 5.5, "Recap before the next topic")
    return hints


def _evidence(u, visits, lexical, hint):
    """Page support from word times, nearby visits and distinctive slide terms."""
    if u.lock:
        return {u.lock.page: 0.}
    scores = {}
    lo = at(visits, u.a - 30)
    hi = at(visits, u.b + 15)
    for i in range(lo, hi+1):
        v = visits[i]
        distance = max(0., v.start-u.b, u.a-v.end)
        proximity = max(0., 1 - distance/15)
        spoken = u.votes[i] / (u.end-u.start)
        visual = .7 * proximity + (3.4 if v.manual else 2.65) * spoken
        if _navigation(visits, i):
            visual *= .08
        scores[v.page] = max(scores.get(v.page, 0.), visual)
    if hint:
        page, bonus, _ = hint
        scores[page] = scores.get(page, 0.) + bonus
    reference = _REFERENCE.search(u.text)
    for page, evidence in lexical.items():
        if page in scores:
            scores[page] += 3.5 * evidence
        elif reference and evidence >= .6:
            # A specific reference may be to an earlier deck, even much later.
            scores[page] = 4.5 * evidence
    return scores


def _paths(units, scores):
    """Max-sum sequence decoding with a penalty for changing subject mid-thought."""
    links = []
    prior = {}
    for i, (u, states) in enumerate(zip(units, scores)):
        current, previous = {}, {}
        penalty = 0.
        if i:
            penalty = .32
            if u.line == units[i-1].line and not _OPEN.search(u.text):
                penalty = .75
            if u.a - units[i-1].b > 1.5 or _OPEN.search(u.text):
                penalty = .08
        best = max(prior, key=prior.get) if prior else None
        for page, score in states.items():
            same = prior.get(page, -math.inf)
            switch = prior.get(best, 0.) - penalty
            previous[page] = page if same >= switch else best
            current[page] = score + max(same, switch)
        prior = current
        links.append(previous)
    page = max(prior, key=prior.get)
    path = []
    for link in reversed(links):
        path.append(page)
        page = link[page]
    return path[::-1]


def _passage(u, page, scores, lexical, hint, visits):
    if u.lock:
        return u.lock
    nearby = [v for v in dict.fromkeys(u.visible) if v is not None and v != page]
    alternative = max((val for key, val in scores.items() if key != page), default=-math.inf)
    close = scores[page] - alternative < .48
    crossing = len(u.visible) > 1
    related = []
    # Related links are evidence of an actual comparison, not every passing frame.
    for other in nearby:
        if lexical.get(other, 0) > .36 or _REFERENCE.search(u.text):
            if any(visits[i].page == other and not _navigation(visits, i) for i in u.votes):
                related.append(other)
    if _REFERENCE.search(u.text) and lexical:
        ranked = sorted(lexical, key=lexical.get, reverse=True)
        other = ranked[0]
        clear = len(ranked) == 1 or lexical[other] - lexical[ranked[1]] >= .04
        if clear and other != page and other not in related and lexical[other] >= .55:
            related.append(other)
    if page is None:
        reason = "No clear slide"
    elif hint and hint[0] == page:
        reason = hint[2]
    elif page not in u.visible:
        reason = "Slide vocabulary" if lexical.get(page) else "Continues the nearby explanation"
    elif crossing:
        reason = "Slide change during speech"
    elif close:
        reason = "Similar support for two pages"
    elif lexical.get(page, 0) > .35:
        reason = "Timing and slide vocabulary agree"
    else:
        reason = "Visible during this passage"
    weak_visual = any(visits[i].review and visits[i].review != "Partial build" for i in u.votes)
    review = bool(crossing or close or page is None or page not in u.visible or related or weak_visual)
    return Passage(u.start, u.end, page, tuple(related), reason, review)


def align(words, slides, documents, *, locks=(), progress=lambda n, stage: None):
    """Pure alignment step. The input text, slide links and visit order stay immutable."""
    visits = slides.visits
    units = segment(words, visits, locks)
    progress(65, "Comparing words with slides")
    topics = Topics(documents, units, visits)
    first_seen = {}
    for v in visits:
        if v.page:
            first_seen.setdefault(v.page, v.start)
    lexical = []
    for u in units:
        matches = topics.scores(u.terms)
        if _PAST.search(u.text):
            # A later example can reuse the same vocabulary. An explicit
            # backward reference should not pick a page never shown so far.
            matches = {p: score for p, score in matches.items()
                       if first_seen.get(p, math.inf) <= u.b}
        lexical.append(matches)
    hints = _transitions(units, visits, lexical)
    progress(80, "Checking slide transitions")
    scores = [_evidence(u, visits, lex, hints.get(i))
              for i, (u, lex) in enumerate(zip(units, lexical))]
    path = _paths(units, scores)
    return tuple(_passage(u, path[i], scores[i], lexical[i], hints.get(i), visits)
                 for i, u in enumerate(units))


def match(track, progress=lambda n, stage: None):
    """Read verified PDF text layers and build a candidate result off the UI thread."""
    if not track.words:
        raise ValueError("Link a word-timed transcript first.")
    slides = track.slides.alignment
    if not slides.decks or not any(v.page for v in slides.visits):
        raise ValueError("Match the video or mark some slide visits first.")
    track.alignment.check_locks(slides)
    locks = [p for p in track.alignment.passages if p.manual]
    total = sum(d.last - d.first + 1 for d in slides.decks)
    docs = {}
    for deck in slides.decks:
        path = deck.verify(track.folder)
        for n in range(deck.first, deck.last+1):
            progress(int(60*len(docs)/total), "Reading slide text")
            docs[Page(deck.id, n)] = page_text(path, deck.id, n)
    passages = align(track.words, slides, docs, locks=locks, progress=progress)
    progress(95, "Verifying word coverage")
    for deck in slides.decks:
        deck.verify(track.folder)
    result = Explanations(passages, visual_id(slides), track.timing)
    result.validate(len(track.words))
    progress(100, "Matched transcript")
    return result
