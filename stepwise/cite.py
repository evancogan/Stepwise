"""APA 7 citations for the links added on the Research page.

Stepwise reads each linked page once, in the background, for its title, authors, date and site name,
and keeps what it found in .stepwise/citations.json. The README's Citations and Attributions section
is built from that, and each "what I learned" note ends with its source's in-text citation. A page
Stepwise can't read is still cited, from its address alone, and anything typed that isn't a link is
listed as written.
"""

import json
import re
import threading
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

FILE = "citations.json"
TIMEOUT = 8  # seconds per page
MAX_BYTES = 800_000  # enough for the <head> of almost any page
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
# Words that mark an author as a group (a company, a team) rather than a person, so it's written as is.
GROUP_WORDS = {"team", "staff", "inc", "inc.", "llc", "ltd", "foundation", "university", "institute", "docs",
               "contributors", "community", "editors", "group", "project", "the", "of", "and", "&"}
TITLE_SEPARATORS = (" | ", " – ", " — ", " - ", " :: ", " · ")

_lock = threading.Lock()  # citations.json is written from lookup threads
_tried: set[str] = set()  # links looked up this session, so a page that can't be read isn't fetched over and over


# --- what was found ------------------------------------------------------

def as_url(text: str) -> str | None:
    """The address to fetch for a resource, or None for one that isn't a link (a book, a person)."""
    text = text.strip()
    if re.match(r"https?://\S+$", text, re.I):
        return text
    if re.match(r"(www\.)?[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?$", text, re.I):
        return "https://" + text
    return None


def host(url: str) -> str:
    return re.sub(r"^www\.", "", urlparse(url).hostname or url)


def short(resource: str) -> str:
    """A few words for the sidebar."""
    return host(url) if (url := as_url(resource)) else resource


def _path(meta: Path) -> Path:
    return meta / FILE


def load(meta: Path) -> dict[str, dict]:
    try:
        return json.loads(_path(meta).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _store(meta: Path, resource: str, found: dict) -> None:
    with _lock:
        known = load(meta)
        known[resource] = found
        tmp = _path(meta).with_suffix(".tmp")
        tmp.write_text(json.dumps(known, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(_path(meta))


def look_up(meta: Path, resources: list[str], done: Callable[[], None] | None = None) -> None:
    """Fetches, in one background thread, each link that hasn't been looked up yet, then calls `done`."""
    known = load(meta)
    todo = [r for r in resources if as_url(r) and r not in _tried and not known.get(r, {}).get("found")]
    if not todo:
        return
    _tried.update(todo)

    def work() -> None:
        for resource in todo:
            retrieved = known.get(resource, {}).get("retrieved") or date.today().isoformat()
            _store(meta, resource, {**read_page(as_url(resource)), "retrieved": retrieved})
        if done:
            done()

    threading.Thread(target=work, daemon=True).start()


# --- reading a page --------------------------------------------------------

class _Head(HTMLParser):
    """Collects a page's <title>, <meta> tags and JSON-LD blocks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, list[str]] = {}
        self.title = ""
        self.ld: list[str] = []
        self._in_title = False
        self._ld: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("itemprop") or "").strip().lower()
            if key and a.get("content", "").strip():
                self.meta.setdefault(key, []).append(" ".join(a["content"].split()))
        elif tag == "title" and not self.title:
            self._in_title = True
        elif tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld = []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._ld is not None:
            self.ld.append("".join(self._ld))
            self._ld = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._ld is not None:
            self._ld.append(data)


def read_page(url: str) -> dict:
    """What a page says about itself. `found` is False when it couldn't be read."""
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Stepwise)",
                                                   "Accept": "text/html,application/xhtml+xml"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            if "html" not in response.headers.get("Content-Type", "html"):
                return {"found": False}
            charset = response.headers.get_content_charset() or "utf-8"
            html = response.read(MAX_BYTES).decode(charset, errors="replace")
    except Exception:  # offline, a bad address, a timeout, a refused request: cite it from the address
        return {"found": False}
    return {**details(html), "found": True}


def _ld_objects(blocks: list[str]) -> list[dict]:
    objects = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            objects.append(node)
            walk(node.get("@graph", []))

    for block in blocks:
        try:
            walk(json.loads(block))
        except ValueError:
            continue
    return objects


def _names(value) -> list[str]:
    """Author names from JSON-LD, which may be a string, an object or a list of either."""
    if isinstance(value, list):
        return [n for v in value for n in _names(v)]
    if isinstance(value, dict):
        value = value.get("name", "")
    return [" ".join(value.split())] if isinstance(value, str) and value.strip() else []


def details(html: str) -> dict:
    head = _Head()
    try:
        head.feed(html)
    except Exception:
        pass
    meta = head.meta

    def first(*keys: str) -> str:
        return next((meta[k][0] for k in keys if meta.get(k)), "")

    articles = [o for o in _ld_objects(head.ld)
                if any(t in str(o.get("@type", "")) for t in ("Article", "Posting", "WebPage", "CreativeWork"))]
    ld = articles[0] if articles else {}
    publisher = ld.get("publisher", {})

    authors = meta.get("citation_author") or _names(ld.get("author")) or [
        a for a in (first("author", "article:author", "parsely-author", "dc.creator", "sailthru.author"),)
        if a and not a.startswith(("http", "@"))]
    headline = _names(ld.get("headline"))
    return {
        "title": (first("citation_title", "og:title", "twitter:title") or (headline[0] if headline else "")
                  or " ".join(head.title.split())),
        "authors": [a for a in dict.fromkeys(authors) if a][:25],
        "date": parse_date(first("citation_publication_date", "citation_date", "article:published_time",
                                 "datepublished", "date", "dc.date", "dc.date.issued", "publish-date",
                                 "parsely-pub-date") or str(ld.get("datePublished", ""))),
        "site": first("og:site_name", "application-name") or (_names(publisher)[:1] or [""])[0],
    }


def parse_date(text: str) -> str:
    """"2023-03-05T10:00Z", "2023/03/05" or "March 5, 2023" -> "2023-03-05"; just "2023" stays a year."""
    text = text.strip()
    if m := re.match(r"(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?", text):
        year, month, day = m.groups()
        return "-".join(f"{int(p):02d}" if i else p for i, p in enumerate((year, month, day)) if p)
    for pattern in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    return ""


# --- APA 7 -----------------------------------------------------------------

def _is_person(name: str, site: str) -> bool:
    words = name.replace(",", " ").split()
    return (1 < len(words) <= 4 and name.lower() != site.lower() and not any(c.isdigit() for c in name)
            and not {w.lower() for w in words} & GROUP_WORDS)


def _initials(given: str) -> str:
    return " ".join("-".join(f"{p[0].upper()}." for p in word.split("-") if p and p[0].isalpha())
                    for word in given.split() if word[0].isalpha())


def _surname(name: str) -> str:
    return name.partition(",")[0].strip() if "," in name else name.split()[-1]


def _apa_name(name: str) -> str:
    """"Jane Q. Doe" or "Doe, Jane" -> "Doe, J. Q."."""
    if "," in name:
        last, _, given = name.partition(",")
    else:
        *given_words, last = name.split()
        given = " ".join(given_words)
    initials = _initials(given)
    return f"{last.strip()}, {initials}" if initials else last.strip()


def _author_list(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]}, & {names[1]}"
    if len(names) > 20:
        return ", ".join(names[:19]) + ", . . . " + names[-1]
    return ", ".join(names[:-1]) + ", & " + names[-1]


def _clean_title(title: str, site: str) -> tuple[str, str]:
    """Drops a "| Site Name" ending from a page title, and takes the site name from it if none is known."""
    for sep in TITLE_SEPARATORS:
        head, found, tail = title.rpartition(sep)
        if not found or not head.strip():
            continue
        tail = tail.strip()
        if site and (tail.lower() in site.lower() or site.lower() in tail.lower()):
            return head.strip(), site
        if not site and len(tail.split()) <= 5:
            return head.strip(), tail
    return title.strip(), site


def _escape(text: str) -> str:
    return re.sub(r"([\\*_`\[\]<>])", r"\\\1", text)


def _end(text: str) -> str:
    """A reference element ends with a period, unless it already ends with punctuation."""
    return text if text.endswith((".", "?", "!")) else text + "."


def _when(iso: str) -> str:
    parts = iso.split("-") if iso else []
    if not parts:
        return "n.d."
    out = parts[0]
    if len(parts) > 1:
        out += f", {MONTHS[int(parts[1]) - 1]}" + (f" {int(parts[2])}" if len(parts) > 2 else "")
    return out


def _retrieved(iso: str) -> str:
    d = date.fromisoformat(iso) if iso else date.today()
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


class Source:
    """One resource, with what's known about it, written as APA 7 asks."""

    def __init__(self, resource: str, found: dict | None):
        found = found or {}
        self.resource = resource
        self.url = as_url(resource)
        self.found = bool(found.get("found"))
        site = found.get("site", "").strip()
        self.title, self.site = _clean_title(" ".join(found.get("title", "").split()), site)
        if self.url and not self.site:
            self.site = host(self.url)
        self.authors = [a for a in found.get("authors", []) if a.strip() and a.lower() != self.site.lower()]
        self.date = found.get("date", "")
        self.retrieved_on = found.get("retrieved", "")

    @property
    def year(self) -> str:
        return self.date[:4] if self.date else "n.d."

    def reference(self) -> str:
        """The entry in the reference list, in Markdown (the title in italics)."""
        if not self.url:
            return _escape(self.resource)
        when = f"({_when(self.date)})."
        title = (f"*{_escape(self.title)}*" + ("" if self.title.endswith(("?", "!")) else ".") if self.title
                 else "[Web page].")
        site = _end(_escape(self.site))
        if self.authors:
            people = [_apa_name(a) if _is_person(a, self.site) else a for a in self.authors]
            parts = [_end(_author_list([_escape(p) for p in people])), when, title, site]
        elif self.title:  # no author: the title moves to the front
            parts = [title, when, site]
        else:  # nothing could be read: the site stands in as the author
            parts = [site, when, title]
        # Undated pages can change, so APA asks for the day they were read.
        link = (f"Retrieved {_retrieved(self.retrieved_on)}, from {self.url}" if not self.date
                else self.url)
        return " ".join([*parts, link])

    def in_text(self) -> str:
        """The parenthetical citation, without its parentheses: (Doe & Lee, 2023)."""
        if not self.url:
            return ""
        if self.authors:
            names = [_surname(a) if _is_person(a, self.site) else a for a in self.authors]
            who = names[0] if len(names) == 1 else " & ".join(names) if len(names) == 2 else f"{names[0]} et al."
        elif self.title:
            words = self.title.split()
            who = f"*{_escape(' '.join(words[:6]) + ('…' if len(words) > 6 else ''))}*"
        else:
            who = _escape(self.site)
        return f"{who}, {self.year}"

    def sort_key(self) -> str:
        text = re.sub(r"[*\\]", "", self.reference()).lower()
        return re.sub(r"^(the|a|an) ", "", text)


def sources(meta: Path, resources: list[str]) -> list[Source]:
    known = load(meta)
    return [Source(r, known.get(r)) for r in resources]


def references(found: list[Source]) -> list[str]:
    """The reference list, in APA order: alphabetical by its first word."""
    return [s.reference() for s in sorted(found, key=Source.sort_key)]


def with_citation(note: str, citation: str) -> str:
    """Ends a note with its in-text citation, inside the final period: "… as Doe showed (Doe, 2023).\""""
    if not citation:
        return note
    if note.endswith(".") and not note.endswith(".."):
        return f"{note[:-1]} ({citation})."
    return f"{note} ({citation})"
