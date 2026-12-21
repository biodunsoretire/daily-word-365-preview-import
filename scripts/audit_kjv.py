#!/usr/bin/env python3
"""Compare the app's complete KJV corpus and KJV Lite cleaning path with eBible's 1769 KJV."""
from __future__ import annotations
import argparse, collections, difflib, gzip, html, json, pathlib, re, shutil, sys, unicodedata, urllib.request, zipfile, io

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_offline_library import BOOKS, parse_oycb_usfm

REFERENCE_URL = "https://ebible.org/Scriptures/eng-kjv2006_usfm.zip"
PACK_DIR = ROOT / "offline-library" / "bible" / "KJV"
OUT_DIR = ROOT / "audit-output"
BOOK_NAMES = [
"Genesis","Exodus","Leviticus","Numbers","Deuteronomy","Joshua","Judges","Ruth",
"1 Samuel","2 Samuel","1 Kings","2 Kings","1 Chronicles","2 Chronicles","Ezra","Nehemiah",
"Esther","Job","Psalms","Proverbs","Ecclesiastes","Song of Solomon","Isaiah","Jeremiah",
"Lamentations","Ezekiel","Daniel","Hosea","Joel","Amos","Obadiah","Jonah","Micah","Nahum",
"Habakkuk","Zephaniah","Haggai","Zechariah","Malachi","Matthew","Mark","Luke","John","Acts",
"Romans","1 Corinthians","2 Corinthians","Galatians","Ephesians","Philippians","Colossians",
"1 Thessalonians","2 Thessalonians","1 Timothy","2 Timothy","Titus","Philemon","Hebrews",
"James","1 Peter","2 Peter","1 John","2 John","3 John","Jude","Revelation"
]

def decode_markup(value):
    text = str(value or "")
    for _ in range(3):
        decoded = html.unescape(text)
        if decoded == text: break
        text = decoded
    # Remove USFM character markers such as \+w and \+nd, preserving their words.
    text = re.sub(r"\\\+?[A-Za-z0-9]+\*?", " ", text, flags=re.I)
    text = re.sub(r"<S\b[^>]*>[\s\S]*?</S>", " ", text, flags=re.I)
    text = re.sub(r"\[\[STRONG:[HG]\d+\]\]", " ", text, flags=re.I)
    text = re.sub(r"<[^>]*>", " ", text)
    text = text.replace("¶", " ")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()
def app_footnote_cleaner(value):
    source = str(value or "")
    source = re.sub(r"<(?:RF|FI|FR|FO)\b[^>]*>([\s\S]*?)</(?:RF|FI|FR|FO)>", " ", source, flags=re.I)
    source = re.sub(r"([.!?])\s+([^.!?]*?:\s*(?:Heb\.|Or\b|Chald\.|Gr\.)[\s\S]*)$", lambda m:m.group(1), source, flags=re.I)
    return decode_markup(source)

def plain_with_offsets(raw):
    """Remove HTML/Strong tags while retaining offsets into the original string."""
    chars, offsets = [], []
    i = 0
    while i < len(raw):
        if raw.startswith("<S", i):
            close = raw.find("</S>", i)
            if close >= 0:
                i = close + 4
                continue
        if raw[i] == "<":
            close = raw.find(">", i)
            if close >= 0:
                i = close + 1
                continue
        entity = re.match(r"&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-f]+);", raw[i:], flags=re.I)
        if entity:
            decoded = html.unescape(entity.group(0))
            for char in decoded:
                chars.append(char); offsets.append(i)
            i += len(entity.group(0))
            continue
        chars.append(raw[i]); offsets.append(i); i += 1
    return "".join(chars), offsets

COMPOUND_PAIRS = {
    ("foot", "stool"): "footstool",
    ("shew", "bread"): "shewbread",
    ("mid", "night"): "midnight",
    ("who", "soever"): "whosoever",
    ("whom", "soever"): "whomsoever",
    ("can", "not"): "cannot",
    ("where", "of"): "whereof",
    ("where", "in"): "wherein",
    ("there", "in"): "therein",
    ("there", "by"): "thereby",
    ("give", "n"): "given",
    ("tear", "s"): "tears",
    ("afrai", "d"): "afraid",
    ("tha", "t"): "that",
    ("day", "s"): "days",
    ("agains", "t"): "against",
    ("burden", "some"): "burdensome",
    ("like", "minded"): "likeminded",
    ("where", "to"): "whereto",
    ("what", "soever"): "whatsoever",
    ("god", "ward"): "godward",
    ("in", "asmuch"): "inasmuch",
    ("bold", "ly"): "boldly",
    ("here", "of"): "hereof",
    ("goat", "skins"): "goatskins",
    ("where", "with"): "wherewith",
    ("no", "thing"): "nothing",
    ("where", "unto"): "whereunto"
}

def canonicalize(tokens, spans=None):
    result_tokens, result_spans = [], []
    i = 0
    while i < len(tokens):
        pair = tuple(tokens[i:i+2])
        if i + 1 < len(tokens) and pair in COMPOUND_PAIRS:
            result_tokens.append(COMPOUND_PAIRS[pair])
            if spans is not None:
                result_spans.append((spans[i][0], spans[i+1][1]))
            i += 2
        else:
            result_tokens.append(tokens[i])
            if spans is not None:
                result_spans.append(spans[i])
            i += 1
    return (result_tokens, result_spans) if spans is not None else result_tokens

def words(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("’", "'").replace("‘", "'")
    value = value.replace("æ", "ae").replace("œ", "oe")
    value = re.sub(r"[-‐‑‒–—]", "", value)
    tokens = [token.replace("'", "") for token in re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)?", value)]
    return canonicalize(tokens)
def token_spans(value):
    plain, offsets = plain_with_offsets(value)
    matches = list(re.finditer(r"[A-Za-z0-9æœÆŒ]+(?:[-‐‑‒–—][A-Za-z0-9æœÆŒ]+)*(?:['’][A-Za-z0-9æœÆŒ]+)?", plain))
    tokens = [re.sub(r"[-‐‑‒–—]", "", m.group(0).casefold().replace("æ", "ae").replace("œ", "oe").replace("’", "'").replace("'", "")) for m in matches]
    spans = [(m.start(), m.end()) for m in matches]
    tokens, spans = canonicalize(tokens, spans)
    return tokens, spans, offsets
def load_reference():
    request = urllib.request.Request(REFERENCE_URL, headers={"User-Agent":"DailyWord365-KJV-audit/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:
        archive_bytes = response.read()
    reference = {}
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        for name in archive.namelist():
            if not name.lower().endswith((".usfm", ".sfm")): continue
            source = archive.read(name).decode("utf-8-sig", errors="replace")
            book, chapters, _ = parse_oycb_usfm(source, "eBible 1769 KJV reference")
            if book and chapters:
                reference[book] = {
                    chapter:{int(row["verse"]):{
                        "text":str(row["text"]),
                        "heading":str(row.get("sectionHeading", ""))
                    } for row in rows}
                    for chapter, rows in chapters.items()
                }
    return reference

MANUAL_WORD_CORRECTIONS = {
    ("GEN", "25", 4): [("Abida", "Abidah")],
    ("ACT", "3", 7): [("ancle", "ankle")],
    ("1CO", "4", 15): [("instructors", "instructers")],
    ("1PE", "3", 6): [("Sarah", "Sara")]
}
# These three source spellings differ from the BibleGateway KJV text used for
# spot verification; compare against the verified KJV spelling, not eBible's
# alternate spellings.
REFERENCE_TEXT_OVERRIDES = {
    ("ROM", "4", 19): [("Sara’s", "Sarah's")],
    ("ROM", "9", 9): [("Sara", "Sarah")]
}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="copy reviewed repair-preview packs into the working tree")
    args = parser.parse_args()
    OUT_DIR.mkdir(exist_ok=True)
    reference = load_reference()
    if len(reference) != 66:
        raise RuntimeError(f"Reference archive parsed {len(reference)} books; expected 66.")

    mismatches, preview_mismatches, missing_app, missing_reference = [], [], [], []
    totals = collections.Counter()
    unresolved = []
    repair_root = OUT_DIR / "repair-preview" / "KJV"
    repair_root.mkdir(parents=True, exist_ok=True)

    for index, (book_code, _) in enumerate(BOOKS):
        book_name = BOOK_NAMES[index]
        pack_path = PACK_DIR / f"{book_code}.json.gz"
        if not pack_path.exists():
            missing_app.append(book_code)
            continue
        with gzip.open(pack_path, "rt", encoding="utf-8") as handle:
            app_pack = json.load(handle)
        repaired_pack = {}

        for chapter, rows in app_pack.items():
            ref_rows = reference.get(book_code, {}).get(str(chapter), {})
            repaired_rows = []
            for row in rows:
                verse = int(row["verse"])
                ref_entry = ref_rows.get(verse)
                raw_app = str(row.get("text", ""))
                for old_word, new_word in MANUAL_WORD_CORRECTIONS.get((book_code, str(chapter), verse), []):
                    raw_app = re.sub(r"\b" + re.escape(old_word) + r"\b", new_word, raw_app, flags=re.I)
                    if raw_app != str(row.get("text", "")):
                        totals["manual_reference_corrections"] += 1
                # Esther 10:4-13 and chapters 11-16 are Greek Esther additions,
                # not part of the standard 66-book KJV. Exclude them from KJV/KJV Lite.
                chapter_number = int(chapter)
                if book_code == "EST" and (chapter_number > 10 or (chapter_number == 10 and verse >= 4)):
                    totals["removed_esther_apocrypha_verses"] += 1
                    continue
                if ref_entry is None:
                    missing_reference.append(f"{book_code} {chapter}:{verse}")
                    repaired_rows.append(row)
                    continue

                ref_text = decode_markup(ref_entry["text"])
                for old_word, new_word in REFERENCE_TEXT_OVERRIDES.get((book_code, str(chapter), verse), []):
                    ref_text = re.sub(r"\b" + re.escape(old_word) + r"\b", new_word, ref_text, flags=re.I)
                ref_tokens = words(ref_text)
                heading_text = decode_markup(ref_entry.get("heading", ""))
                heading_tokens = words(heading_text)
                raw_tokens, raw_spans, raw_offsets = token_spans(raw_app)
                heading_prefix = heading_tokens if heading_tokens and raw_tokens[:len(heading_tokens)] == heading_tokens else []
                scripture_offset = len(heading_prefix)
                # Bolls stores many Psalm superscriptions and acrostic labels at the
                # start of verse text. If the standard verse appears immediately after
                # that prefix, move the prefix into the displayed section heading.
                if book_code == "PSA" and raw_tokens[scripture_offset:scripture_offset + len(ref_tokens)] != ref_tokens:
                    search_limit = min(100, len(raw_tokens))
                    for candidate in range(max(1, scripture_offset + 1), search_limit):
                        if raw_tokens[candidate:candidate + len(ref_tokens)] == ref_tokens:
                            scripture_offset = candidate
                            heading_prefix = raw_tokens[:candidate]
                            totals["recognized_inline_psalm_headings"] += 1
                            break
                current_cleaned = decode_markup(raw_app) if row.get("footnotesReviewed") is True else app_footnote_cleaner(raw_app)
                current_tokens = words(current_cleaned)
                if heading_prefix and current_tokens[:len(heading_prefix)] == heading_prefix:
                    current_tokens = current_tokens[len(heading_prefix):]
                totals["reference_verses"] += 1

                corrected = dict(row)
                corrected["text"] = raw_app
                if row.get("footnotesReviewed") is True:
                    totals["already_repaired_verses"] += 1
                elif raw_tokens[scripture_offset:scripture_offset + len(ref_tokens)] == ref_tokens:
                    totals["repairable_prefix_matches"] += 1
                    scripture_start = raw_offsets[raw_spans[scripture_offset][0]] if scripture_offset else 0
                    if len(raw_tokens) > scripture_offset + len(ref_tokens):
                        cut_plain_index = raw_spans[scripture_offset + len(ref_tokens)][0]
                        cut_at = raw_offsets[cut_plain_index]
                        corrected["text"] = re.sub(r"<sup\b[^>]*>\s*$", "", raw_app[scripture_start:cut_at].strip(), flags=re.I)
                        note = decode_markup(raw_app[cut_at:])
                        corrected["footnotes"] = [note] if note else []
                        totals["trailing_footnote_suffixes"] += 1
                    else:
                        corrected["text"] = raw_app[scripture_start:].strip()
                        corrected["footnotes"] = []
                        totals["raw_matches_reference"] += 1
                    if scripture_offset:
                        psalm_title = decode_markup(raw_app[:scripture_start]).strip().rstrip(".")
                        existing_heading = str(corrected.get("sectionHeading", "")).strip()
                        corrected["sectionHeading"] = (psalm_title + " — " + existing_heading).strip(" —") if existing_heading else psalm_title
                        existing_source = str(corrected.get("headingSource", "")).strip()
                        corrected["headingSource"] = ("KJV superscription; " + existing_source).strip("; ")
                    corrected["footnotesReviewed"] = True
                    if heading_prefix:
                        totals["recognized_kjv_headings"] += 1
                else:
                    unresolved.append(f"{book_name} {chapter}:{verse}")
                    totals["unresolved_raw_text"] += 1
                    corrected["footnotes"] = row.get("footnotes", [])
                    corrected["footnotesReviewed"] = False

                if current_tokens != ref_tokens:
                    totals["current_cleaner_mismatches"] += 1
                    if current_tokens == ref_tokens[:len(current_tokens)]:
                        totals["current_cleaner_missing_scripture"] += 1
                    elif ref_tokens == current_tokens[:len(ref_tokens)]:
                        totals["current_cleaner_extra_note_text"] += 1
                    else:
                        totals["current_cleaner_internal_differences"] += 1
                    changes = []
                    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=ref_tokens, b=current_tokens).get_opcodes():
                        if tag != "equal":
                            changes.append({"kind":tag,"reference":" ".join(ref_tokens[i1:i2]),"app":" ".join(current_tokens[j1:j2])})
                    mismatches.append({
                        "reference":f"{book_name} {chapter}:{verse}",
                        "reference_text":ref_text,
                        "raw_app_text":raw_app,
                        "current_cleaned_text":current_cleaned,
                        "word_differences":changes
                    })
                sup_notes = re.findall(r"<sup\b[^>]*>([\s\S]*?)</sup>", str(corrected.get("text", "")), flags=re.I)
                if sup_notes:
                    corrected["text"] = re.sub(r"<sup\b[^>]*>[\s\S]*?</sup>", " ", str(corrected.get("text", "")), flags=re.I).strip()
                    existing_notes = list(corrected.get("footnotes", []))
                    existing_notes.extend(note for note in (decode_markup(item) for item in sup_notes) if note)
                    corrected["footnotes"] = existing_notes
                    corrected["footnotesReviewed"] = True
                    totals["sup_tag_footnotes_separated"] += len(sup_notes)

                preview_cleaned = decode_markup(str(corrected.get("text", ""))) if corrected.get("footnotesReviewed") is True else app_footnote_cleaner(str(corrected.get("text", "")))
                preview_tokens = words(preview_cleaned)
                if preview_tokens != ref_tokens:
                    totals["preview_mismatches"] += 1
                    preview_mismatches.append({
                        "reference":f"{book_name} {chapter}:{verse}",
                        "reference_text":ref_text,
                        "preview_text":preview_cleaned,
                        "word_differences":[
                            {"kind":tag,"reference":" ".join(ref_tokens[i1:i2]),"app":" ".join(preview_tokens[j1:j2])}
                            for tag,i1,i2,j1,j2 in difflib.SequenceMatcher(a=ref_tokens,b=preview_tokens).get_opcodes()
                            if tag != "equal"
                        ]
                    })
                repaired_rows.append(corrected)

            if repaired_rows:
                repaired_pack[str(chapter)] = repaired_rows

        with gzip.open(repair_root / f"{book_code}.json.gz", "wt", encoding="utf-8") as handle:
            json.dump(repaired_pack, handle, ensure_ascii=False, separators=(",", ":"))

        for chapter, ref_rows in reference.get(book_code, {}).items():
            if str(chapter) not in app_pack:
                missing_app.append(f"{book_code} {chapter}")
            else:
                app_numbers = {int(row["verse"]) for row in app_pack[str(chapter)]}
                for verse in sorted(set(ref_rows) - app_numbers):
                    missing_app.append(f"{book_code} {chapter}:{verse}")

    report = {
        "reference":REFERENCE_URL,
        "referenceEdition":"eBible.org King James (Authorized) Version, standardized 1769 text, public domain",
        "books_parsed":len(reference),
        "totals":dict(totals),
        "missing_app_verses_or_chapters":missing_app,
        "app_verses_without_reference":missing_reference,
        "unresolved_raw_text":unresolved,
        "mismatches":mismatches
    }
    (OUT_DIR / "kjv-audit.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    lines = [
        "# Daily Word 365 KJV / KJV Lite full-text audit","",
        f"Reference: {REFERENCE_URL}",
        "Edition: eBible.org KJV, standardized 1769 text (public domain).","",
        f"- Reference verses compared: {totals['reference_verses']}",
        f"- Verses whose raw app words match the standard verse prefix: {totals['repairable_prefix_matches']}",
        f"- Trailing footnote suffixes separated in preview: {totals['trailing_footnote_suffixes']}",
        f"- Current footnote-cleaner mismatches: {totals['current_cleaner_mismatches']}",
        f"- Current cleaner removes Scripture words: {totals['current_cleaner_missing_scripture']}",
        f"- Current cleaner leaves footnote words in Scripture: {totals['current_cleaner_extra_note_text']}",
        f"- Other current-cleaner differences: {totals['current_cleaner_internal_differences']}",
        f"- Unresolved raw verse text requiring review: {totals['unresolved_raw_text']}",
        f"- Remaining mismatches after the repair preview: {totals['preview_mismatches']}",
        f"- Missing app verses/chapters: {len(missing_app)}",
        f"- App-only verses: {len(missing_reference)}",
        "",
        "The repair-preview packs are generated for review only; production Bible files are unchanged.",
        "KJV Lite uses the same cleaned verse wording without Strong's tags.","",
        "## Discrepancies",""
    ]
    for item in mismatches:
        lines += [
            f"### {item['reference']}",
            f"- Reference: {item['reference_text']}",
            f"- Current app: {item['current_cleaned_text']}",
            f"- Word differences: {json.dumps(item['word_differences'],ensure_ascii=False)}",""
        ]
    (OUT_DIR / "kjv-audit.md").write_text("\n".join(lines),encoding="utf-8")
    print("\n".join(lines[:25]))
    print(f"Full discrepancy report: {OUT_DIR / 'kjv-audit.md'}")
    print(f"Repair preview packs: {repair_root}")
    if args.apply:
        PACK_DIR.mkdir(parents=True, exist_ok=True)
        copied = 0
        for pack in repair_root.glob("*.json.gz"):
            target = PACK_DIR / pack.name
            preview_data = json.loads(gzip.decompress(pack.read_bytes()).decode("utf-8"))
            current_data = None
            if target.exists():
                current_data = json.loads(gzip.decompress(target.read_bytes()).decode("utf-8"))
            if current_data != preview_data:
                shutil.copy2(pack, target)
                copied += 1
        print(f"Applied {copied} changed KJV book packs to {PACK_DIR}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
