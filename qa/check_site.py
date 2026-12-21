"""Offline site health gate for Balkazar EN and Traditional Chinese pages.

Checks tracked HTML for semantic essentials and resolves local page/assets links.
No third-party URLs or logins are requested.
"""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
import sys

ROOT = Path(__file__).resolve().parent.parent

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.html_lang = ""
        self.viewport = False
        self.headings = 0
        self.title = False
        self.links = []
        self.errors = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.html_lang = a.get("lang", "")
        if tag == "h1":
            self.headings += 1
        if tag == "title":
            self.title = True
        if tag == "meta" and a.get("name") == "viewport":
            self.viewport = "width=device-width" in a.get("content", "")
        if tag == "img":
            if "alt" not in a:
                self.errors.append("image missing alt attribute (empty alt allowed for decoration)")
            self.links.append(("image", a.get("src", "")))
        if tag == "script" and a.get("src"):
            self.links.append(("script", a["src"]))
        if tag == "link" and a.get("rel") in {"stylesheet", "icon", "manifest"}:
            self.links.append(("linked asset", a.get("href", "")))
        if tag == "a" and a.get("href"):
            self.links.append(("link", a["href"]))
        if a.get("id"):
            if a["id"] in self.ids:
                self.errors.append("duplicate element id " + a["id"])
            self.ids.add(a["id"])

def resolve_link(page, url):
    if not url or url.startswith(("mailto:", "tel:", "#", "data:", "javascript:", "sms:")):
        return None
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc:
        return None
    path = unquote(parsed.path)
    if not path:
        return None
    location = (ROOT / path.lstrip("/")) if path.startswith("/") else (page.parent / path)
    location = location.resolve()
    if not location.is_relative_to(ROOT):
        return "escapes website directory"
    if location.is_dir():
        location = location / "index.html"
    elif not location.suffix:
        location = location / "index.html"
    if not location.is_file():
        return "missing local file " + str(location.relative_to(ROOT))
    return None

# Event lifecycle regression: offline, no provider calls or publication.
from datetime import datetime, timezone, timedelta
import json
from urllib.parse import urljoin, parse_qs

SITE = "https://balkazar.org/"

class EventLifecycleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.jsonld = []
        self._script = None
        self.cards = []
        self._articles = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and a.get("type") == "application/ld+json":
            self._script = []
        if tag == "article":
            classes = set(a.get("class", "").split())
            self._articles.append(
                {"past": "past" in classes, "links": []}
                if "event-card" in classes else None
            )
        if tag == "a" and a.get("href"):
            href = a["href"]
            self.links.append(href)
            for card in self._articles:
                if card is not None:
                    card["links"].append(href)

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            self.jsonld.append(json.loads("".join(self._script)))
            self._script = None
        if tag == "article" and self._articles:
            card = self._articles.pop()
            if card is not None:
                self.cards.append(card)

def aware_timestamp(value):
    if not isinstance(value, str):
        raise ValueError("missing event timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("event timestamp must include an explicit UTC offset")
    return dt

def event_phase(event, now):
    """Archive at the exact scheduled end, not the start or midnight.

    Time classification is not proof of performance. Older explicitly
    completed records can lack an end time; never invent their duration.
    """
    start = aware_timestamp(event.get("startDate"))
    if now.utcoffset() is None:
        raise ValueError("comparison time must be timezone-aware")
    end_value = event.get("endDate")
    status = event.get("eventStatus", "").rsplit("/", 1)[-1]
    if status not in ("EventScheduled", "EventCompleted"):
        raise ValueError("event status requires explicit lifecycle review")
    if not end_value:
        if status == "EventCompleted" and start <= now:
            return "past"
        raise ValueError("scheduled event requires an explicit endDate")
    end = aware_timestamp(end_value)
    if end <= start:
        raise ValueError("event end must follow start")
    if now >= end:
        return "past"
    if now >= start:
        return "ongoing"
    return "upcoming"

def calendar_cta(href):
    u = urlsplit(href)
    return (unquote(u.path).lower().endswith(".ics") or
            (u.hostname == "calendar.google.com" and
             "TEMPLATE" in parse_qs(u.query).get("action", [])))

def canonical_target(base_url, href):
    u = urlsplit(urljoin(base_url, href))
    if u.scheme != "https" or u.netloc != "balkazar.org":
        return None
    path = u.path.removesuffix("/index.html")
    return path.rstrip("/") + "/"

def parse_lifecycle_page(page):
    doc = EventLifecycleParser()
    doc.feed(page.read_text(encoding="utf-8"))
    doc.close()
    return doc

def event_record(doc):
    records = [e for e in doc.jsonld if isinstance(e, dict) and
               e.get("@type") == "MusicEvent"]
    if len(records) != 1:
        raise ValueError("expected exactly one MusicEvent JSON-LD record")
    return records[0]

def event_lifecycle_selftest():
    start = datetime.fromisoformat("2030-01-01T20:00:00+08:00")
    end = start + timedelta(minutes=90)
    event = {"startDate": start.isoformat(), "endDate": end.isoformat(),
             "eventStatus": "https://schema.org/EventScheduled"}
    for at, expected in (
        (start - timedelta(seconds=1), "upcoming"),
        (start, "ongoing"),
        (end - timedelta(seconds=1), "ongoing"),
        (end.astimezone(timezone.utc), "past"),
        (end + timedelta(seconds=1), "past"),
    ):
        if event_phase(event, at) != expected:
            raise AssertionError("event boundary regression: " + expected)
    for bad in (
        dict(event, endDate=start.isoformat()),
        dict(event, endDate=None),
        dict(event, startDate="2030-01-01T20:00:00"),
    ):
        try:
            event_phase(bad, start)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid timestamp accepted")
    legacy = dict(event, endDate=None,
                  eventStatus="https://schema.org/EventCompleted")
    if event_phase(legacy, end) != "past":
        raise AssertionError("legacy archive regression")
    if not calendar_cta("../assets/a.ics") or not calendar_cta(
        "https://calendar.google.com/calendar/render?action=TEMPLATE"
    ) or calendar_cta("https://facebook.com/events/123/"):
        raise AssertionError("calendar CTA classification regression")
    doc = EventLifecycleParser()
    doc.feed('<article class="event-card past"><a href="gig/">Archive</a>'
             '<a href="gig/">Read</a></article>')
    if doc.cards != [{"past": True, "links": ["gig/", "gig/"]}]:
        raise AssertionError("event card parsing regression")
    for prefix in ("", "zh/"):
        target = "/" + prefix + "events/2030-01-01-test/"
        detail_url = SITE.rstrip("/") + target
        index_url = SITE + prefix + "events/"
        for href in ("./", "index.html", target, detail_url):
            if canonical_target(detail_url, href) != target:
                raise AssertionError("document-relative MusicEvent URL regression")
        if canonical_target(index_url, "2030-01-01-test/") != target:
            raise AssertionError("index-relative event card URL regression")
        if canonical_target(detail_url, "../") == target:
            raise AssertionError("incorrect MusicEvent URL accepted")
    print("PASS: event lifecycle boundary and parser self-tests")

def check_event_lifecycle(now):
    problems = []
    roots = {"en": ROOT / "events", "zh": ROOT / "zh" / "events"}
    # Only dated event detail directories; historical festival pages are
    # intentionally not treated as individual MusicEvent records.
    slugs = set()
    for folder in roots.values():
        slugs.update(p.parent.name for p in folder.glob("*/index.html")
                     if len(p.parent.name) >= 11 and
                     p.parent.name[:4].isdigit() and
                     p.parent.name[4] == "-" and p.parent.name[7] == "-")
    indexes = {lang: parse_lifecycle_page(folder / "index.html")
               for lang, folder in roots.items()}
    for slug in sorted(slugs):
        pair = {}
        for lang, folder in roots.items():
            page = folder / slug / "index.html"
            label = str(page.relative_to(ROOT))
            if not page.is_file():
                problems.append(label + ": missing bilingual event detail")
                continue
            prefix = "zh/" if lang == "zh" else ""
            index_url = SITE + prefix + "events/"
            target = "/" + prefix + "events/" + slug + "/"
            try:
                doc = parse_lifecycle_page(page)
                event = event_record(doc)
                phase = event_phase(event, now)
                pair[lang] = (aware_timestamp(event["startDate"]),
                              aware_timestamp(event["endDate"])
                              if event.get("endDate") else None,
                              phase)
                detail_url = SITE.rstrip("/") + target
                record_url = event.get("url")
                if (not isinstance(record_url, str) or not record_url.strip() or
                        record_url.strip().startswith(("#", "?")) or
                        canonical_target(detail_url, record_url) != target):
                    problems.append(label + ": MusicEvent URL differs from archive URL")
                if phase == "past" and any(calendar_cta(h) for h in doc.links):
                    problems.append(label + ": expired calendar CTA")
                matches = [c for c in indexes[lang].cards if any(
                    canonical_target(index_url, h) == target for h in c["links"]
                )]
                if len(matches) != 1:
                    problems.append(label + ": expected one matching event card")
                elif matches[0]["past"] != (phase == "past"):
                    problems.append(label + ": event card lifecycle mismatch (" + phase + ")")
                elif phase == "past" and any(calendar_cta(h) for h in matches[0]["links"]):
                    problems.append(label + ": expired calendar CTA on archive card")
            except (ValueError, TypeError, KeyError) as exc:
                problems.append(label + ": " + str(exc))
        if len(pair) == 2 and pair["en"] != pair["zh"]:
            problems.append(slug + ": EN/zh start/end/lifecycle disagree")
    print(f"Event lifecycle QA: {len(slugs)} dated bilingual event pairs")
    return problems

def main():
    pages = sorted(p for p in ROOT.rglob("*.html") if all(
        excluded not in p.parts for excluded in {".git", "node_modules", ".venv", "qa-artifacts"}
    ))
    problems = []
    english = chinese = 0
    for page in pages:
        doc = PageParser()
        doc.feed(page.read_text(encoding="utf-8"))
        rel = page.relative_to(ROOT)
        zh = rel.parts[0] == "zh"
        english += not zh
        chinese += zh
        expected = "zh" if zh else "en"
        if not doc.html_lang.lower().startswith(expected):
            problems.append(f"{rel}: HTML language should be {expected!r}, got {doc.html_lang!r}")
        if not doc.viewport:
            problems.append(f"{rel}: responsive viewport meta missing")
        if not doc.title:
            problems.append(f"{rel}: document title missing")
        if doc.headings != 1:
            problems.append(f"{rel}: expected one h1, got {doc.headings}")
        for kind, link in doc.links:
            result = resolve_link(page, link)
            if result:
                problems.append(f"{rel}: {kind} {link!r}: {result}")
        for error in doc.errors:
            problems.append(f"{rel}: {error}")
    event_lifecycle_selftest()
    problems.extend(check_event_lifecycle(datetime.now(timezone.utc)))
    print(f"Static QA: {len(pages)} pages ({english} EN, {chinese} zh-Hant)")
    if problems:
        print("\n".join("- " + issue for issue in problems))
        print(f"FAIL: {len(problems)} site problems")
        return 1
    print("PASS: page language, viewport, titles, H1, image alts and all local assets/links")
    return 0

if __name__ == "__main__":
    sys.exit(main())
