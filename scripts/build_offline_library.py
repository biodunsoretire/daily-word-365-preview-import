#!/usr/bin/env python3
"""Build compressed, book-sized offline Bible and commentary packs."""
import concurrent.futures
import gzip
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path("offline-library")
BOOKS = [
    ("GEN",50),("EXO",40),("LEV",27),("NUM",36),("DEU",34),("JOS",24),("JDG",21),("RUT",4),
    ("1SA",31),("2SA",24),("1KI",22),("2KI",25),("1CH",29),("2CH",36),("EZR",10),("NEH",13),
    ("EST",10),("JOB",42),("PSA",150),("PRO",31),("ECC",12),("SNG",8),("ISA",66),("JER",52),
    ("LAM",5),("EZK",48),("DAN",12),("HOS",14),("JOL",3),("AMO",9),("OBA",1),("JON",4),
    ("MIC",7),("NAM",3),("HAB",3),("ZEP",3),("HAG",2),("ZEC",14),("MAL",4),("MAT",28),
    ("MRK",16),("LUK",24),("JHN",21),("ACT",28),("ROM",16),("1CO",16),("2CO",13),("GAL",6),
    ("EPH",6),("PHP",4),("COL",4),("1TH",5),("2TH",3),("1TI",6),("2TI",4),("TIT",3),
    ("PHM",1),("HEB",13),("JAS",5),("1PE",5),("2PE",3),("1JN",5),("2JN",1),("3JN",1),("JUD",1),("REV",22)
]
BASE = "https://bible.helloao.org/api"

def get_json(url, attempts=5):
    for n in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent":"DailyWord365-offline-library-builder/1.0"})
            with urllib.request.urlopen(req, timeout=45) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if n == attempts - 1:
                raise
        except Exception:
            if n == attempts - 1:
                raise
        time.sleep(1.5 * (n + 1))

def write_pack(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))

def extract_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(extract_text(part) for part in value).strip()
    if isinstance(value, dict):
        return extract_text(value.get("text", value.get("content", "")))
    return ""

def has_paragraph_marker(value):
    if isinstance(value, dict):
        if value.get("type") == "line_break" or value.get("lineBreak") is True:
            return isinstance(value.get("paragraph"), str) and bool(value.get("paragraph").strip())
        return any(has_paragraph_marker(v) for v in value.values())
    if isinstance(value, list):
        return any(has_paragraph_marker(v) for v in value)
    return False

def resolve_bsb_id():
    data = get_json(f"{BASE}/available_translations.json")
    rows = data.get("translations", []) if isinstance(data, dict) else []
    for row in rows:
        if str(row.get("language", "")).lower() != "eng":
            continue
        hay = " ".join(str(row.get(k, "")) for k in ("id", "shortName", "englishName", "name")).lower()
        if "berean standard bible" in hay or str(row.get("shortName", "")).lower() == "bsb":
            return row.get("id")
    raise RuntimeError("Could not resolve the Berean Standard Bible structure source")

def parse_structure(content):
    result = {}
    heading = ""
    heading_pending = False
    paragraph_pending = True
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind in ("heading", "hebrew_subtitle"):
            value = extract_text(item.get("content", item.get("text", item.get("heading", ""))))
            if value:
                heading = value
                heading_pending = True
                paragraph_pending = True
            continue
        if kind == "line_break":
            if isinstance(item.get("paragraph"), str) and item["paragraph"].strip():
                paragraph_pending = True
            continue
        if kind != "verse":
            continue
        number = item.get("number")
        try:
            number = int(number)
        except (TypeError, ValueError):
            continue
        value = extract_text(item.get("content", item.get("text", ""))).strip()
        if not value:
            continue
        result[number] = {
            "paragraphStart": bool(paragraph_pending),
            "sectionHeading": heading if heading_pending else "",
        }
        heading_pending = False
        paragraph_pending = False
        if has_paragraph_marker(item.get("content", [])):
            paragraph_pending = True
    return result

def build_structure():
    translation_id = resolve_bsb_id()
    jobs = [(book, chapter) for book, count in BOOKS for chapter in range(1, count + 1)]
    structure = {book: {} for book, _ in BOOKS}
    print(f"Fetching sectional headings and paragraph structure from {translation_id}…", flush=True)
    def fetch(job):
        book, chapter = job
        return book, chapter, get_json(f"{BASE}/{translation_id}/{book}/{chapter}.json")
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(fetch, job) for job in jobs]
        done = 0
        for future in concurrent.futures.as_completed(futures):
            book, chapter, data = future.result()
            content = (data or {}).get("chapter", {}).get("content", [])
            parsed = parse_structure(content)
            if parsed:
                structure[book][str(chapter)] = parsed
            done += 1
            if done % 100 == 0:
                print(f"Structure: {done}/{len(jobs)} chapters checked", flush=True)
    return structure

def build_bible(translation, structure):
    print(f"Fetching complete {translation} text from Bolls Life…", flush=True)
    url = f"https://bolls.life/static/translations/{translation}.json"
    rows = get_json(url)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"No complete Bible data returned for {translation}")
    grouped = {}
    for row in rows:
        book, chapter = str(row.get("book")), str(row.get("chapter"))
        grouped.setdefault(book, {}).setdefault(chapter, []).append({
            "verse": int(row.get("verse", 0)),
            "text": str(row.get("text", ""))
        })
    for book, _ in BOOKS:
        book_number = next(i + 1 for i, item in enumerate(BOOKS) if item[0] == book)
        chapters = grouped.get(str(book_number), {})
        for chapter, verses in chapters.items():
            metadata = structure.get(book, {}).get(str(chapter), {})
            for verse in verses:
                meta = metadata.get(int(verse["verse"]), {})
                verse["paragraphStart"] = bool(meta.get("paragraphStart", False))
                verse["sectionHeading"] = str(meta.get("sectionHeading", ""))
                verse["headingSource"] = (
                    "Berean Standard Bible sectional headings" if translation == "BSB"
                    else "BSB sectional headings used as structural guide"
                ) if verse["sectionHeading"] else ""
        if chapters:
            write_pack(ROOT / "bible" / translation / f"{book}.json.gz", chapters)
    print(f"{translation}: {len(rows):,} verses packaged with sectional structure.", flush=True)

def fetch_commentary_chapter(args):
    slug, book, chapter = args
    return slug, book, chapter, get_json(f"{BASE}/c/{slug}/{book}/{chapter}.json")

def build_commentary(slug):
    jobs = [(slug, book, chapter) for book, count in BOOKS for chapter in range(1, count + 1)]
    packed = {book: {} for book, _ in BOOKS}
    print(f"Fetching {slug}: {len(jobs)} chapters…", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(fetch_commentary_chapter, job) for job in jobs]
        done = 0
        for future in concurrent.futures.as_completed(futures):
            _, book, chapter, data = future.result()
            if data and data.get("chapter"):
                packed[book][str(chapter)] = data
            done += 1
            if done % 100 == 0:
                print(f"{slug}: {done}/{len(jobs)} chapters checked", flush=True)
    count = 0
    for book, chapters in packed.items():
        if chapters:
            write_pack(ROOT / "commentaries" / slug / f"{book}.json.gz", chapters)
            count += len(chapters)
    print(f"{slug}: {count} commentary chapters packaged.", flush=True)

import re
import io
import zipfile

class CCELBlockParser(__import__("html.parser", fromlist=["HTMLParser"]).HTMLParser):
    """Extract CCEL headings and paragraph blocks without losing nested text."""
    BLOCK_TAGS = {"h1","h2","h3","h4","h5","h6","p","blockquote"}
    SKIP_TAGS = {"script","style","nav","header","footer"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.tag = None
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            if self.tag:
                self._finish()
            self.tag = tag
            self.parts = []

    def handle_endtag(self, tag):
        if self.tag == tag:
            self._finish()
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data):
        if self.tag and not self.skip_depth:
            value = " ".join(data.split())
            if value:
                self.parts.append(value)

    def _finish(self):
        value = " ".join(self.parts).strip()
        if value:
            self.blocks.append((self.tag, value))
        self.tag = None
        self.parts = []

def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent":"DailyWord365-offline-library-builder/1.0"})
    with urllib.request.urlopen(req, timeout=45) as response:
        return response.read().decode("utf-8", errors="replace")

def build_ccel_song_of_solomon():
    """Restore all eight unabridged Matthew Henry Song of Solomon chapters."""
    chapter_pages = ["ii", "iii", "iv", "v", "vi", "vii", "viii", "ix"]
    packed = {}
    for chapter, suffix in enumerate(chapter_pages, 1):
        url = f"https://ccel.org/ccel/henry/mhc3/mhc3.Song.{suffix}.html"
        parser = CCELBlockParser()
        parser.feed(fetch_text(url))
        entries, introduction = [], []
        section_heading, section_parts, section_verse = "", [], None

        def finish_section():
            nonlocal section_heading, section_parts, section_verse
            if section_verse is not None and section_parts:
                body = " ".join(section_parts).strip()
                if section_heading:
                    body = section_heading + "\n" + body
                entries.append({"type":"verse","number":section_verse,"content":body})
            section_heading, section_parts, section_verse = "", [], None

        for tag, value in parser.blocks:
            if tag in ("h4","h5","h6"):
                finish_section()
                section_heading = value
            elif tag in ("h1","h2","h3"):
                if section_verse is None and not entries:
                    introduction.append(value)
                else:
                    section_parts.append(value)
            elif tag == "p":
                match = re.match(r"^(\d{1,2})\s+(.+)$", value)
                if section_verse is None and match:
                    section_verse = int(match.group(1))
                    section_parts.append(value)
                elif section_verse is None:
                    introduction.append(value)
                else:
                    section_parts.append(value)
            elif tag == "blockquote":
                if section_verse is not None:
                    section_parts.append(value)
        finish_section()
        if len(entries) < 2:
            raise RuntimeError(f"CCEL Song of Solomon chapter {chapter}: found only {len(entries)} commentary sections")
        packed[str(chapter)] = {
            "chapter":{"introduction":" ".join(introduction).strip(),"content":entries},
            "source":"CCEL, Matthew Henry's Commentary on the Whole Bible, Volume III (unabridged)",
            "sourceUrl":url
        }
        print(f"Matthew Henry Song of Solomon {chapter}: {len(entries)} commentary sections.", flush=True)
    write_pack(ROOT / "commentaries" / "matthew-henry" / "SNG.json.gz", packed)
    print("Matthew Henry: restored all 8 Song of Solomon chapters from CCEL.", flush=True)

OYCB_USFM_URL = "https://ebible.org/Scriptures/yor_usfm.zip"
OYCB_BOOK_CODES = {book:book for book,_ in BOOKS}

def clean_usfm_verse(value):
    value = re.sub(r"\\f\b.*?\\f\*", " ", value, flags=re.S)
    value = re.sub(r"\\x\b.*?\\x\*", " ", value, flags=re.S)
    # USFM \w words may carry attributes after a pipe, e.g. |strong="G3752".
    # Keep the Greek word itself but never publish source metadata as scripture.
    value = re.sub(r'\|?(?:strong|lemma|x-morph|src|gloss)="[^"]*"', " ", value, flags=re.I)
    value = re.sub(r"\\[a-zA-Z0-9]+\*?", " ", value)
    value = value.replace("|", " ")
    return re.sub(r"\s+", " ", value).strip()

def parse_oycb_usfm(source, heading_source="Original translation section heading"):
    """Parse standard USFM while retaining original section headings and paragraph markers."""
    id_match = re.search(r"\\id\s+([A-Z0-9]{3})", source)
    if not id_match:
        return None, {}, 0
    book = OYCB_BOOK_CODES.get(id_match.group(1))
    if not book:
        return None, {}, 0
    # Footnotes and cross-references are not verse text or section headings.
    source = re.sub(r"\\f\b.*?\\f\*", " ", source, flags=re.S)
    source = re.sub(r"\\x\b.*?\\x\*", " ", source, flags=re.S)
    marker_re = re.compile(r"\\([A-Za-z0-9]+(?:-[A-Za-z0-9]+)?\*?)")
    markers = list(marker_re.finditer(source))
    chapters = {}
    chapter = None
    current_verse = None
    current_last = None
    current_text = []
    pending_heading = ""
    paragraph_pending = True
    heading_markers = {"s","s1","s2","s3","s4","sr","ms","ms1","ms2","ms3","mr","d","qa","sp"}
    paragraph_markers = {"p","m","pi","pi1","pi2","mi","pc","pr","q","q1","q2","q3","q4","qm","qr","li","li1","li2","b","nb"}
    heading_count = 0

    def flush_verse():
        nonlocal current_verse, current_last, current_text, pending_heading, paragraph_pending
        if current_verse is None or chapter is None:
            current_verse = current_last = None
            current_text = []
            return
        text_value = clean_usfm_verse(" ".join(current_text))
        if text_value:
            rows = chapters.setdefault(str(chapter), [])
            for number in range(current_verse, (current_last or current_verse) + 1):
                rows.append({
                    "verse": number,
                    "text": text_value,
                    "paragraphStart": bool(paragraph_pending) if number == current_verse else False,
                    "sectionHeading": pending_heading if number == current_verse else "",
                    "headingSource": heading_source if number == current_verse and pending_heading else ""
                })
            if pending_heading:
                pending_heading = ""
            paragraph_pending = False
        current_verse = current_last = None
        current_text = []

    for index, marker in enumerate(markers):
        name = marker.group(1).rstrip("*")
        stop = markers[index + 1].start() if index + 1 < len(markers) else len(source)
        content = source[marker.end():stop].strip()
        if name == "c":
            flush_verse()
            match = re.match(r"(\d+)", content)
            chapter = int(match.group(1)) if match else None
            if chapter is not None:
                chapters.setdefault(str(chapter), [])
        elif name == "v":
            flush_verse()
            match = re.match(r"(\d+)(?:-(\d+))?\s*(.*)$", content, flags=re.S)
            if match:
                current_verse = int(match.group(1))
                current_last = int(match.group(2) or current_verse)
                current_text = [match.group(3)] if match.group(3) else []
        elif name in heading_markers:
            flush_verse()
            heading = clean_usfm_verse(content)
            if heading:
                pending_heading = heading
                heading_count += 1
        elif name in paragraph_markers:
            flush_verse()
            paragraph_pending = True
        elif name in {"f","x"}:
            # Their full spans were removed above; marker content is ignored.
            continue
        elif current_verse is not None and content:
            # Inline character markers (e.g. add, w, bd, it) retain their words.
            current_text.append(content)
    flush_verse()
    return book, chapters, heading_count

USFM_TRANSLATIONS = {
    "OYCB": {"url":"https://ebible.org/Scriptures/yor_usfm.zip","heading_source":"Original OYCB Yoruba heading","licence":"CC BY-SA 4.0","notice":"Biblica Open Yoruba Contemporary Bible; Copyright © 2009, 2017 Biblica, Inc.; used under CC BY-SA 4.0. Source: https://ebible.org/yor/ ."},
    "IBO": {"url":"https://ebible.org/Scriptures/ibo_usfm.zip","heading_source":"Original Igbo section heading","licence":"CC BY-SA 4.0","notice":"Biblica Open Igbo Contemporary Bible; CC BY-SA 4.0. Source: https://ebible.org/ibo/ ."},
    "LSG": {"url":"https://ebible.org/Scriptures/fraLSG_usfm.zip","heading_source":"Original Louis Segond 1910 section heading","licence":"Public Domain","notice":"Louis Segond 1910; public-domain edition. Source: https://ebible.org/fraLSG/ ."},
    "OST": {"url":"https://ebible.org/Scriptures/fra_fob_usfm.zip","heading_source":"Original Ostervald section heading","licence":"Public Domain","notice":"Ostervald Bible; public-domain edition. Source: https://ebible.org/fra_fob/ ."},
    "BLI": {"url":"https://ebible.org/Scriptures/porbr2018_usfm.zip","heading_source":"Original Bíblia Livre section heading","licence":"CC BY 3.0 Brazil","notice":"Bíblia Livre (porbr2018); Creative Commons Attribution 3.0 Brazil. Source: https://ebible.org/porbr2018/ ."},
    "HAU": {"url":"https://ebible.org/Scriptures/hausa_usfm.zip","heading_source":"Original Biblica Open Hausa section heading","licence":"CC BY-SA 4.0","notice":"Biblica® Open Hausa Contemporary Bible™ (2020), Copyright © 2009, 2020 Biblica, Inc.; CC BY-SA 4.0. Original work available at www.biblica.com and open.bible. Changes: USFM converted to compressed chapter JSON and structural markers retained. Source: https://ebible.org/hausa/ ."},
    "HEB": {"url":"https://ebible.org/Scriptures/hebwlc_usfm.zip","heading_source":"Westminster Leningrad Codex section heading","licence":"Public Domain","books":[book for book,_ in BOOKS[:39]],"notice":"Westminster Leningrad Codex Hebrew Old Testament, Westminster Hebrew Institute, Philadelphia; Public Domain. Chapter alignment: Malachi 3:19-24 is presented as Malachi 4:1-6 to match the app navigator. Source: https://ebible.org/hebwlc/ ."},
    "GRK": {"url":"https://ebible.org/Scriptures/grcsbl_usfm.zip","heading_source":"SBL Greek New Testament section heading","licence":"CC BY 4.0","books":[book for book,_ in BOOKS[39:]],"notice":"The SBL Greek New Testament, Copyright © 2010 Society of Biblical Literature and Logos Bible Software; CC BY 4.0. Changes: USFM converted to compressed chapter JSON and structural markers retained. Source: https://ebible.org/grcsbl/ ."},
    "LAT": {"url":"https://ebible.org/Scriptures/latVUC_usfm.zip","heading_source":"Clementine Vulgate section heading","licence":"Public Domain","notice":"Clementine Vulgate of 1598 with Glossa Ordinaria Migne edition 1880; Public Domain. Packaged for the app's existing 66-book navigator; additional deuterocanonical books are not included in this build. Source: https://ebible.org/latVUC/ ."},
    "LXXSUP": {"url":"https://ebible.org/Scriptures/grclxx_usfm.zip","heading_source":"eBible.org Greek Septuagint section heading (Ecclesiastes supplement)","licence":"Public Domain","books":["ECC"],"output_translation":"LXX","notice":"Ancient Greek Septuagint (Ecclesiastes supplement), eBible.org edition GRCLXX; source identifies the text as Public Domain. Converted from USFM to compressed chapter JSON; source: https://ebible.org/details.php?id=grclxx ."}
}

def build_usfm_translation(translation):
    """Download, validate and package the licensed testament/canon scope for an edition."""
    config = USFM_TRANSLATIONS[translation]
    output_translation = config.get("output_translation", translation)
    expected_books = config.get("books", [book for book, _ in BOOKS])
    expected_book_rows = [(book, count) for book, count in BOOKS if book in expected_books]
    req = urllib.request.Request(config["url"], headers={"User-Agent":"DailyWord365-offline-library-builder/1.0"})
    with urllib.request.urlopen(req, timeout=120) as response:
        archive_bytes = response.read()
    books_found, total_headings = {}, 0
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        for name in archive.namelist():
            if not name.lower().endswith((".usfm", ".sfm")):
                continue
            source = archive.read(name).decode("utf-8-sig", errors="replace")
            book, chapters, heading_count = parse_oycb_usfm(source, config["heading_source"])
            if book and chapters:
                if book in books_found:
                    raise RuntimeError(f"{translation}: duplicate USFM book {book}")
                books_found[book] = chapters
                total_headings += heading_count
    # The Hebrew Tanakh numbers Malachi as three chapters; split its final
    # six verses into chapter 4 to match the app's standard 66-book navigator.
    if translation == "HEB" and "MAL" in books_found and "4" not in books_found["MAL"]:
        malachi_three = books_found["MAL"].get("3", [])
        final_verses = [row for row in malachi_three if int(row["verse"]) > 18]
        if len(final_verses) == 6 and [int(row["verse"]) for row in final_verses] == [19, 20, 21, 22, 23, 24]:
            books_found["MAL"]["3"] = [row for row in malachi_three if int(row["verse"]) <= 18]
            books_found["MAL"]["4"] = [{**row, "verse": int(row["verse"]) - 18} for row in final_verses]
        else:
            raise RuntimeError("HEB MAL: expected Tanakh chapter 3 verses 19-24 for alignment with app chapter 4")
    expected = set(expected_books)
    missing = sorted(expected - set(books_found))
    if missing:
        raise RuntimeError(f"{translation} archive is missing books: " + ", ".join(missing))
    total = 0
    for book, chapter_count in expected_book_rows:
        chapters = books_found[book]
        missing_chapters = [str(n) for n in range(1, chapter_count + 1) if not chapters.get(str(n))]
        if missing_chapters:
            raise RuntimeError(f"{translation} {book} is missing chapters: {', '.join(missing_chapters)}")
        for chapter_number, rows in chapters.items():
            numbers = [int(row["verse"]) for row in rows]
            if not numbers or numbers != sorted(numbers) or len(numbers) != len(set(numbers)):
                raise RuntimeError(f"{translation} {book} {chapter_number}: invalid verse sequence")
        write_pack(ROOT / "bible" / output_translation / f"{book}.json.gz", chapters)
        total += sum(len(v) for v in chapters.values())
    print(f"{translation}: validated {len(books_found)} books, {total:,} verses, {total_headings:,} headings ({config['licence']}).", flush=True)

def build_weymouth():
    """Download and validate Weymouth's 27 public-domain NT book texts."""
    # Project Gutenberg's Weymouth NT books are numbered consecutively in
    # canonical NT order: Matthew #8828 through Revelation #8854.
    nt_books = BOOKS[39:]
    packed_books = {}
    for offset, (book, chapter_count) in enumerate(nt_books):
        book_name = book
        ebook_id = 8828 + offset
        url = f"https://www.gutenberg.org/cache/epub/{ebook_id}/pg{ebook_id}.txt"
        source = fetch_text(url)
        if "Weymouth New Testament in Modern Speech" not in source:
            raise RuntimeError(f"WEY {book_name}: source title check failed for eBook {ebook_id}")
        book_match = re.search(r"^Book\s+(\d+)\s+(.+?)\s*$", source, re.MULTILINE)
        expected_number = 40 + offset
        if not book_match or int(book_match.group(1)) != expected_number:
            raise RuntimeError(f"WEY {book_name}: unexpected source book marker in eBook {ebook_id}")
        chapters = {}
        current = None
        current_chapter = None
        for line in source.splitlines():
            match = re.match(r"^\s*(\d{3}):(\d{3})\s*(.*)$", line)
            if match:
                chapter_number, verse_number = int(match.group(1)), int(match.group(2))
                verse_text = match.group(3).strip()
                # Gutenberg's Luke text contains one demonstrable chapter typo:
                # Luke 8:23 is labelled 002:023 between 008:022 and 008:024.
                # When an existing active chapter is followed by its exact next
                # verse under a lower, already-seen chapter label, retain the
                # active chapter and report the source correction.
                if current_chapter is not None and chapter_number != current_chapter:
                    active_rows = chapters[str(current_chapter)]
                    previous_number = int(active_rows[-1]["verse"]) if active_rows else 0
                    if chapter_number < current_chapter and verse_number == previous_number + 1 and str(chapter_number) in chapters:
                        print(f"WEY {book_name}: corrected source marker {chapter_number:03d}:{verse_number:03d} to {current_chapter:03d}:{verse_number:03d}.", flush=True)
                        chapter_number = current_chapter
                current = chapters.setdefault(str(chapter_number), [])
                current_chapter = chapter_number
                if current:
                    previous_number = int(current[-1]["verse"])
                    if previous_number > verse_number:
                        raise RuntimeError(f"WEY {book_name} {chapter_number}: out-of-order verse {verse_number} after {previous_number}")
                    if previous_number == verse_number:
                        # Merge a repeated Gutenberg marker only when it is the
                        # same verse; never create a duplicate verse record.
                        previous_text = current[-1]["text"]
                        if verse_text and verse_text not in previous_text:
                            current[-1]["text"] = (previous_text + " " + verse_text).strip()
                        continue
                current.append({"verse": verse_number, "text": verse_text})
            elif current is not None and line.strip():
                current[-1]["text"] = (current[-1]["text"] + " " + line.strip()).strip()
        expected_chapters = {str(n) for n in range(1, chapter_count + 1)}
        if set(chapters) != expected_chapters:
            missing = sorted(expected_chapters - set(chapters), key=int)
            extra = sorted(set(chapters) - expected_chapters, key=int)
            raise RuntimeError(f"WEY {book_name}: chapter coverage mismatch; missing={missing}, extra={extra}")
        for chapter_number, rows in chapters.items():
            numbers = [int(row["verse"]) for row in rows]
            if not numbers or numbers != list(range(1, len(numbers) + 1)):
                raise RuntimeError(f"WEY {book_name} {chapter_number}: verse sequence is not contiguous from 1")
            if any(not row["text"] for row in rows):
                raise RuntimeError(f"WEY {book_name} {chapter_number}: empty verse text")
        packed_books[book] = chapters
        verse_total = sum(len(rows) for rows in chapters.values())
        print(f"WEY {book_name}: validated {chapter_count} chapters, {verse_total} verses (eBook {ebook_id}).", flush=True)

    total_verses = 0
    for book, chapters in packed_books.items():
        write_pack(ROOT / "bible" / "WEY" / f"{book}.json.gz", chapters)
        total_verses += sum(len(rows) for rows in chapters.values())
    print(f"WEY: validated 27 New Testament books, 260 chapters, {total_verses:,} verses.", flush=True)


LXX_SWETE_BOOKS = [
    ("GEN", "01.Genesis.txt"), ("EXO", "02.Exodus.txt"), ("LEV", "03.Leviticus.txt"),
    ("NUM", "04.Numeri.txt"), ("DEU", "05.Deuteronomium.txt"), ("JOS", "06.Josue.txt"),
    ("JDG", "08.Judices.txt"), ("RUT", "10.Ruth.txt"), ("1SA", "11.Regnorum_I.txt"),
    ("2SA", "12.Regnorum_II.txt"), ("1KI", "13.Regnorum_III.txt"), ("2KI", "14.Regnorum_IV.txt"),
    ("1CH", "15.Paralipomenon_I.txt"), ("2CH", "16.Paralipomenon_II.txt"),
    ("EZR", "18.Esdras_B.txt"), ("EST", "19.Esther.txt"), ("JOB", "32.Job.txt"),
    ("PSA", "27.Psalmi.txt"), ("PRO", "29.Proverbia.txt"), ("ECC", None),
    ("SNG", "31.Canticum.txt"), ("ISA", "48.Isaias.txt"), ("JER", "49.Jeremias.txt"),
    ("LAM", "51.Threni_seu_Lamentationes.txt"), ("EZK", "53.Ezechiel.txt"),
    ("DAN", "57.Daniel_Theodotionis_versio.txt"), ("HOS", "36.Osee.txt"),
    ("JOL", "39.Joel.txt"), ("AMO", "37.Amos.txt"), ("OBA", "40.Abdias.txt"),
    ("JON", "41.Jonas.txt"), ("MIC", "38.Michaeas.txt"), ("NAM", "42.Nahum.txt"),
    ("HAB", "43.Habacuc.txt"), ("ZEP", "44.Sophonias.txt"), ("HAG", "45.Aggaeus.txt"),
    ("ZEC", "46.Zacharias.txt"), ("MAL", "47.Malachias.txt")
]
LXX_SWETE_SOURCE = "https://raw.githubusercontent.com/nathans/lxx-swete/26bad3eb42bba98471d154c954e36a6f30a0279d/data/"

def join_greek_tokens(tokens):
    text_value = " ".join(tokens).strip()
    return re.sub(r"\s+([,.;:!?··;)\]»”’])", r"\1", text_value)

def build_swete_lxx():
    """Build the verified 38-book Swete Greek OT scope for the app's OT navigator."""
    packed = {}
    for book, filename in LXX_SWETE_BOOKS:
        if not filename:
            continue
        chapter_count = next(count for code, count in BOOKS if code == book)
        source_chapter_count = 23 if book == "EZR" else (29 if book == "PRO" else chapter_count)
        source = fetch_text(LXX_SWETE_SOURCE + filename)
        chapters = {}
        for line in source.splitlines():
            match = re.match(r"^(\d+)\.(\d+)\.(\d+)\s+(.+?)\s*$", line)
            if not match:
                continue
            source_book, chapter, verse = map(int, match.group(1, 2, 3))
            token = match.group(4)
            if chapter < 1 or chapter > source_chapter_count or verse < 1:
                continue
            rows = chapters.setdefault(str(chapter), {})
            rows.setdefault(verse, []).append(token)
        expected = set(range(1, source_chapter_count + 1))
        missing = sorted(expected - {int(ch) for ch in chapters})
        if missing:
            raise RuntimeError(f"LXX {book}: Swete source missing app chapters {missing}")
        normalized = {}
        for chapter in sorted(expected):
            verse_map = chapters[str(chapter)]
            if not verse_map:
                raise RuntimeError(f"LXX {book} {chapter}: no verse text")
            verse_numbers = sorted(verse_map)
            if verse_numbers != sorted(set(verse_numbers)):
                raise RuntimeError(f"LXX {book} {chapter}: duplicate or unordered verse sequence")
            normalized[str(chapter)] = [
                {"verse": number, "text": join_greek_tokens(verse_map[number])}
                for number in verse_numbers
            ]
            if any(not row["text"] for row in normalized[str(chapter)]):
                raise RuntimeError(f"LXX {book} {chapter}: empty verse text")
        if book == "EZR":
            packed["EZR"] = {str(n): normalized[str(n)] for n in range(1, 11)}
            packed["NEH"] = {str(n): normalized[str(n + 10)] for n in range(1, 14)}
            write_pack(ROOT / "bible" / "LXX" / "EZR.json.gz", packed["EZR"])
            write_pack(ROOT / "bible" / "LXX" / "NEH.json.gz", packed["NEH"])
            print("LXX EZR/NEH: split Greek Esdras B into 10 Ezra and 13 Nehemiah chapters.", flush=True)
        else:
            packed[book] = normalized
            write_pack(ROOT / "bible" / "LXX" / f"{book}.json.gz", normalized)
            print(f"LXX {book}: validated {source_chapter_count} source chapters, {sum(map(len, normalized.values()))} verses.", flush=True)
    if len(packed) != 38:
        raise RuntimeError(f"LXX: expected 38 Swete app-mapped book packs (including the Ezra/Nehemiah split), found {len(packed)}")
    print("LXX: packaged 37 Swete source works as 38 app-mapped Old Testament book packs from the pinned transcription under CC BY-SA 4.0; Ecclesiastes is supplied separately.", flush=True)


LXX_EXTENDED_SOURCE_BOOKS = [
    ("EST", "Esther (Greek, Additions A–F)", list(range(1, 11)), "19.Esther.txt"),
    ("1ES", "1 Esdras", list(range(1, 10)), "17.Esdras_A.txt"),
    ("JDT", "Judith", list(range(1, 17)), "20.Judith.txt"),
    ("TOB", "Tobit", list(range(1, 15)), "21.Tobias.txt"),
    ("1MA", "1 Maccabees", list(range(1, 17)), "23.Machabaeorum_i.txt"),
    ("2MA", "2 Maccabees", list(range(1, 16)), "24.Machabaeorum_ii.txt"),
    ("3MA", "3 Maccabees", list(range(1, 8)), "25.Machabaeorum_iii.txt"),
    ("4MA", "4 Maccabees", list(range(1, 19)), "26.Machabaeorum_iv.txt"),
    # The pinned transcription omits Ode 4; preserve the source's chapter numbering.
    ("ODE", "Odes", [1, 2, 3, *range(5, 15)], "28.Odae.txt"),
    # The pinned transcription omits Wisdom 15; do not invent or renumber it.
    ("WIS", "Wisdom of Solomon", [*range(1, 15), *range(16, 21)], "33.Sapientia_Salomonis.txt"),
    ("SIR", "Sirach", list(range(1, 52)), "34.Ecclesiasticus.txt"),
    ("PS2", "Psalms of Solomon", list(range(1, 19)), "35.Psalmi_Salomonis.txt"),
    ("PS151", "Psalm 151", [1], "27.Psalmi.txt"),
    ("BAR", "Baruch", list(range(1, 6)), "50.Baruch.txt"),
    ("LJE", "Letter of Jeremiah", [1], "52.Epistula_Jeremiae.txt"),
    ("SUS", "Susanna (Greek)", [1], "54.Susanna_translatio_Graeca.txt"),
    ("DANOG", "Daniel (Old Greek)", list(range(1, 13)), "56.Daniel_translatio_Graeca.txt"),
    ("BEL", "Bel and the Dragon (Greek)", [1], "58.Bel_et_Draco_translatio_Graeca.txt"),
]

def build_extended_swete_lxx():
    """Build additional Septuagint books from the same pinned Swete transcription."""
    total_chapters = total_verses = 0
    for book, title, chapter_numbers, filename in LXX_EXTENDED_SOURCE_BOOKS:
        source = fetch_text(LXX_SWETE_SOURCE + filename)
        grouped = {}
        ps151_started = False
        for line in source.splitlines():
            match = re.match(r"^(\d+)\.(\d+)\.(\d+)\s+(.+?)\s*$", line)
            if not match:
                continue
            chapter, verse = map(int, match.group(2, 3))
            token = match.group(4)
            # Letter of Jeremiah is stored in chapter 0; map it to chapter 1
            # and merge its unnumbered title (verse 0) into the opening verse.
            if book == "PS151":
                # Swete encodes the psalm's superscription under verse 6 before
                # the numbered verses. Skip that header block; keep the true vv. 1–7.
                if chapter != 151 or verse <= 0:
                    continue
                if verse == 1:
                    ps151_started = True
                if ps151_started:
                    grouped.setdefault(1, {}).setdefault(verse, []).append(token)
            elif book == "LJE":
                grouped.setdefault(1, {}).setdefault(max(1, verse), []).append(token)
            elif chapter > 0 and verse > 0:
                grouped.setdefault(chapter, {}).setdefault(verse, []).append(token)
        expected = set(chapter_numbers)
        missing = sorted(expected - set(grouped))
        if missing:
            raise RuntimeError(f"LXXEXT {book} ({title}): source missing chapters {missing}")
        packed = {}
        for chapter in sorted(expected):
            verse_map = grouped[chapter]
            if not verse_map:
                raise RuntimeError(f"LXXEXT {book} {chapter}: no verse text")
            packed[str(chapter)] = [
                {"verse": verse, "text": join_greek_tokens(verse_map[verse])}
                for verse in sorted(verse_map)
            ]
            if any(not row["text"] for row in packed[str(chapter)]):
                raise RuntimeError(f"LXXEXT {book} {chapter}: empty verse text")
        write_pack(ROOT / "bible" / "LXXEXT" / f"{book}.json.gz", packed)
        verses = sum(len(rows) for rows in packed.values())
        total_chapters += len(chapter_numbers)
        total_verses += verses
        print(f"LXXEXT {book}: validated {len(chapter_numbers)} chapters, {verses} verses ({title}).", flush=True)
    print(f"LXXEXT: packaged {len(LXX_EXTENDED_SOURCE_BOOKS)} additional Greek books, {total_chapters} chapters, {total_verses:,} verses under CC BY-SA 4.0.", flush=True)

def build_oycb():
    build_usfm_translation("OYCB")

def main():
    structure = build_structure()
    build_bible("KJV", structure)
    # Reconcile KJV verse/footnote boundaries against the public-domain 1769 reference.
    # This preserves Strong's markup while preventing marginal notes from replacing Scripture.
    subprocess.run([sys.executable, str(pathlib.Path(__file__).with_name("audit_kjv.py")), "--apply"], check=True)
    build_bible("BSB", structure)
    build_weymouth()
    build_swete_lxx()
    build_extended_swete_lxx()
    build_usfm_translation("LXXSUP")
    build_commentary("john-gill")
    build_commentary("matthew-henry")
    build_ccel_song_of_solomon()
    for translation in ("OYCB", "IBO", "LSG", "OST", "BLI", "HAU", "HEB", "GRK", "LAT"):
        build_usfm_translation(translation)
    manifest = {
        "schemaVersion": 1,
        "generatedFrom": "Free Use Bible API (HelloAO), Bolls Life, CCEL, eBible.org and Open Greek and Latin / First1KGreek",
        "bibles": ["KJV", "BSB", "WEY", "LXX", "LXXEXT", "OYCB", "IBO", "LSG", "OST", "BLI", "HAU", "HEB", "GRK", "LAT"],
        "commentaries": ["john-gill", "matthew-henry"],
        "books": [{"id": b, "chapters": c} for b, c in BOOKS],
        "assets": [str(path.relative_to(ROOT)).replace("\\\\", "/") for path in sorted(ROOT.rglob("*.json.gz"))],
        "notes": [
            "KJV: public domain; base text supplied by Bolls Life, with verse/footnote boundaries reconciled against the eBible.org standardized 1769 KJV reference by scripts/audit_kjv.py.",
            "BSB: public domain (CC0); Berean Standard Bible.",
            "WEY: Weymouth New Testament in Modern Speech, third edition (1913); public-domain historical text. Converted into compressed chapter JSON; New Testament only, 27 books and 260 chapters.",
            "LXX: 39-book Old Testament coverage. 38 books use Swete, The Old Testament in Greek according to the Septuagint; digital transcription by Open Greek and Latin / First1KGreek and Nathan D. Smith, CC BY-SA 4.0. Proverbs retains Swete's 29-chapter Greek arrangement rather than forcing the 31-chapter Hebrew/English numbering. Ecclesiastes is supplemented from eBible.org GRCLXX, identified by that source as Public Domain. Each source and licence is separately attributed; source files are converted to chapter JSON. Swete source: https://github.com/nathans/lxx-swete ; pinned revision: 26bad3eb42bba98471d154c954e36a6f30a0279d ; CC BY-SA 4.0: https://creativecommons.org/licenses/by-sa/4.0/ ; Ecclesiastes supplement: https://ebible.org/details.php?id=grclxx .",
            "LXXEXT: Additional Greek Septuagint books from Henry Barclay Swete's edition, transcribed by Open Greek and Latin / First1KGreek and redistributed via nathans/lxx-swete at pinned revision 26bad3eb42bba98471d154c954e36a6f30a0279d. Digital text and annotations CC BY-SA 4.0. Includes Esther (with Greek Additions A–F in their Swete positions), 1 Esdras, Judith, Tobit, 1–4 Maccabees, Odes (including the Prayer of Manasseh), Wisdom of Solomon, Sirach, Psalms of Solomon, Psalm 151, Baruch, Letter of Jeremiah, Susanna, Old Greek Daniel, and Bel and the Dragon. The pinned transcription omits Odes 4 and Wisdom 15; these chapter numbers are not fabricated or silently renumbered. Letter of Jeremiah's source chapter 0 is mapped to one reader chapter while retaining its verse divisions. Source: https://github.com/nathans/lxx-swete ; licence: https://creativecommons.org/licenses/by-sa/4.0/ .",
            USFM_TRANSLATIONS["LXXSUP"]["notice"],
            "John Gill and Matthew Henry: public-domain commentary texts.",
            "OYCB: " + USFM_TRANSLATIONS["OYCB"]["notice"],
            "IBO: " + USFM_TRANSLATIONS["IBO"]["notice"],
            "LSG: " + USFM_TRANSLATIONS["LSG"]["notice"],
            "OST: " + USFM_TRANSLATIONS["OST"]["notice"],
            "BLI: " + USFM_TRANSLATIONS["BLI"]["notice"],
            "HAU: " + USFM_TRANSLATIONS["HAU"]["notice"],
            "HEB: " + USFM_TRANSLATIONS["HEB"]["notice"],
            "GRK: " + USFM_TRANSLATIONS["GRK"]["notice"],
            "LAT: " + USFM_TRANSLATIONS["LAT"]["notice"],
            "Commentary API source: https://bible.helloao.org/ ; API terms: https://bible.helloao.org/docs/terms.html"
        ]
    }
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("Offline library build completed.", flush=True)

if __name__ == "__main__":
    main()
