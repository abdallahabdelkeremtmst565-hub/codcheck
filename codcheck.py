#!/usr/bin/env python3
"""codcheck: check a courier cash-on-delivery statement against your store orders.
Standard library only.

  codcheck.py recon --orders O --statement S --map MAP.json [--rates RATES.json] --out DIR

It lists rows to look at and the money involved. It does not decide who is right and
it changes nothing anywhere. Inputs: .csv or .xlsx (first sheet).
"""
import argparse, contextlib, csv, io, json, os, re, sys, zipfile, posixpath, zlib
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

__version__ = "0.1.15"
ROW = "\x00row"  # row-number key: a header cannot contain NUL, so no user column can collide
AR = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


class UserError(Exception):
    pass


def clip(v, n=200):
    """Shorten an untrusted value for messages and finding details; flatten control characters."""
    v = re.sub(r"[\x00-\x1f\x7f]+", " ", str(v))
    return v if len(v) <= n else v[:n] + f"... ({len(v) - n} more characters)"


# ---------- reading ----------
# Limits. Tests and users can change them on the module (storecheck.MAX_ROWS = ...).
MAX_FILE_MB = 50        # size of the file on disk
MAX_PART_MB = 100       # decompressed size of any one part inside an .xlsx
MAX_ROWS = 200000       # data rows per file
MAX_CELLS = 3000000     # rows x columns
WARNINGS = []           # notes about the files just read (shown on screen and in summary.md)
MAX_DATA_MB = 200       # total text in all cells of one file (memory budget)
MAX_COLS = 1000
MAX_SHARED_STRINGS = 1000000


def _limit(n_mb):
    return int(n_mb * 1024 * 1024)


class _Capped:
    """File-like wrapper that refuses to hand out more than `cap` bytes."""

    def __init__(self, f, cap, label):
        self.f, self.left, self.label, self.tail = f, cap, label, b""

    def read(self, n=-1):
        data = self.f.read(65536 if n is None or n < 0 else min(n, 65536))
        window = self.tail + data
        if b"<!DOCTYPE" in window or b"<!ENTITY" in window:
            raise UserError(f"{self.label}: contains a DOCTYPE/entity declaration, refusing to read it")
        self.tail = window[-16:]
        self.left -= len(data)
        if self.left < 0:
            raise UserError(f"{self.label}: more than {MAX_PART_MB} MB after unzipping, refusing to read it")
        return data

    def close(self):
        self.f.close()


def _col(ref):
    m = re.match(r"[A-Z]+", ref or "")
    if not m or len(m.group(0)) > 3:
        raise ValueError("bad cell reference")
    n = 0
    for ch in m.group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _xml_stream(z, name, path):
    info = z.getinfo(name)
    if info.file_size > _limit(MAX_PART_MB):
        raise UserError(f"{path}: part {name} is {info.file_size // 1048576} MB after unzipping (limit {MAX_PART_MB} MB)")
    with z.open(name) as head:  # quick refusal; the stream wrapper checks every byte as well
        if b"<!DOCTYPE" in head.read(65536):
            raise UserError(f"{path}: part {name} contains a DOCTYPE declaration, refusing to read it")
    return _Capped(z.open(name), _limit(MAX_PART_MB), f"{path}:{name}")


META_MAX_MB = 2  # workbook.xml and its relationships are tiny; anything bigger is refused, never read


def _read_meta(z, name, path):
    """Read a small workbook metadata part with the same protections as the data parts:
    declared size and real bytes are capped, DOCTYPE/entity declarations refused."""
    cap = _limit(META_MAX_MB)
    if z.getinfo(name).file_size > cap:
        raise UserError(f"{clip(path)}: part {name} is larger than {META_MAX_MB} MB after unzipping, refusing to read it")
    buf, total = [], 0
    with z.open(name) as f:
        while True:
            c = f.read(65536)
            if not c:
                break
            total += len(c)
            if total > cap:
                raise UserError(f"{clip(path)}: part {name} is larger than {META_MAX_MB} MB after unzipping, refusing to read it")
            buf.append(c)
    data = b"".join(buf)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise UserError(f"{clip(path)}: part {name} contains a DOCTYPE/entity declaration, refusing to read it")
    return data


def _first_sheet(z, names, path):
    """The workbook's first tab, found through workbook.xml and its relationships. If that cannot be
    resolved the file is refused: guessing by file name can read the wrong tab and give a wrong answer."""
    sheets = [n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
    if not sheets:
        raise UserError(f"{clip(path)}: no worksheet found")
    if "xl/workbook.xml" not in names:
        if len(sheets) == 1:
            return sheets[0]
        raise UserError(f"{clip(path)}: the workbook has no tab list and several sheets, so the first tab cannot be told. Save it again as .xlsx or CSV")
    why = "tab list not found"
    try:
        wb = ET.fromstring(_read_meta(z, "xl/workbook.xml", path))
        first = wb.find("m:sheets/m:sheet", NS)
        rid = first.get("{%s}id" % NS["r"]) if first is not None else None
        if rid:
            rels = ET.fromstring(_read_meta(z, "xl/_rels/workbook.xml.rels", path))
            for rel in rels:
                if rel.get("Id") == rid:
                    t = posixpath.normpath((rel.get("Target") or "").lstrip("/"))
                    if not t.startswith("xl/"):
                        t = posixpath.normpath("xl/" + t)
                    if t in names:
                        return t
            why = "the first tab points to a sheet that is not in the file"
    except (ET.ParseError, OSError, KeyError, zipfile.BadZipFile, zlib.error, AttributeError) as e:
        why = f"workbook metadata unreadable ({type(e).__name__})"
    raise UserError(f"{clip(path)}: cannot tell which sheet is the first tab ({why}). Save it again as .xlsx or CSV rather than risk reading the wrong sheet")


def iter_xlsx(path):
    """Yield rows (lists of str) from the first sheet, with size caps and clean errors."""
    nof = 0
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise UserError(f"{path}: not a valid .xlsx file")
    try:
        with z:
            names = z.namelist()
            ss = []
            if "xl/sharedStrings.xml" in names:
                cur = None
                with contextlib.closing(_xml_stream(z, "xl/sharedStrings.xml", path)) as src:
                    for ev, el in ET.iterparse(src, events=("start", "end")):
                        if ev == "start" and el.tag == "{%s}si" % NS["m"]:
                            cur = []
                        elif ev == "end" and el.tag == "{%s}t" % NS["m"] and cur is not None:
                            cur.append(el.text or "")
                        elif ev == "end" and el.tag == "{%s}si" % NS["m"]:
                            ss.append("".join(cur or []))
                            cur = None
                            el.clear()
                            if len(ss) > MAX_SHARED_STRINGS:
                                raise UserError(f"{path}: more than {MAX_SHARED_STRINGS} shared strings")
            with contextlib.closing(_xml_stream(z, _first_sheet(z, names, path), path)) as src:
                for ev, r in ET.iterparse(src, events=("end",)):
                    if r.tag != "{%s}row" % NS["m"]:
                        continue
                    row, pos = [], 0
                    for c in r.findall("m:c", NS):
                        i = _col(c.get("r")) if c.get("r") else pos
                        if i >= MAX_COLS:
                            raise UserError(f"{path}: more than {MAX_COLS} columns")
                        row.extend([""] * (i - len(row)))
                        t, v = c.get("t"), c.find("m:v", NS)
                        if t == "inlineStr":
                            val = "".join(x.text or "" for x in c.iter("{%s}t" % NS["m"]))
                        elif v is None:
                            val = ""
                            if c.find("m:f", NS) is not None:
                                nof += 1   # a formula the file never calculated: its value is unknown, not empty
                        elif t == "s":
                            idx = int(v.text)
                            if idx < 0 or idx >= len(ss):
                                raise ValueError("shared string index out of range")
                            val = ss[idx]
                        else:
                            val = v.text or ""
                        if i < len(row):
                            row[i] = val
                        else:
                            row.append(val)
                        pos = i + 1
                    r.clear()
                    yield row
            if nof and (msg := f"{clip(path, 80)}: {nof} formula cell(s) have no saved result (the file was never calculated in Excel), so they are blank here and their value is unknown. Open the file in Excel, save it, and run again.") not in WARNINGS:
                WARNINGS.append(msg)
    except UserError:
        raise
    except (ET.ParseError, ValueError, KeyError, IndexError, TypeError, AttributeError,
            zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as e:
        raise UserError(f"{clip(path)}: damaged or unsupported .xlsx ({type(e).__name__}: {clip(e)})")


def _sniff_encoding(path):
    with open(path, "rb") as f:
        head = f.read(65536)
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return ["utf-16"]
    if b"\x00" in head:
        raise UserError(f"{path}: looks like a binary or UTF-16 file without a BOM. Save it as CSV UTF-8 and try again")
    import codecs
    dec = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                dec.decode(chunk)
            dec.decode(b"", final=True)
        return ["utf-8-sig"]
    except UnicodeDecodeError:
        return ["cp1256"]


def iter_csv(path):
    encs = _sniff_encoding(path)
    for k, enc in enumerate(encs):
        try:
            with open(path, "r", encoding=enc, errors="strict", newline="") as f:
                sample = f.read(4096)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
                except csv.Error:
                    dialect = csv.excel
                for row in csv.reader(f, dialect):
                    yield row
                return
        except UnicodeDecodeError:
            if k == len(encs) - 1:
                raise UserError(f"{path}: cannot decode the file text")
            continue
        except csv.Error as e:
            raise UserError(f"{clip(path)}: CSV problem ({clip(e)})")


def iter_rows(path):
    if not os.path.exists(path):
        raise UserError(f"file not found: {path}")
    if os.path.getsize(path) > _limit(MAX_FILE_MB):
        raise UserError(f"{path}: file is larger than {MAX_FILE_MB} MB, split it first")
    return iter_xlsx(path) if path.lower().endswith(".xlsx") else iter_csv(path)


def read_table(path):
    """Return (header, list of dict rows). Row numbers count the rows that have data, header = row 1. Empty rows are skipped, so a number can be lower than the Excel row."""
    header, out, cells, seen, chars = None, [], 0, 0, 0
    # A cp1256 retry restarts the generator, so collect afresh each time it is created.
    for r in iter_rows(path):
        if not any(c.strip() for c in r):
            continue
        if header is None:
            header = [h.strip() for h in r]
            if len(header) > MAX_COLS:
                raise UserError(f"{path}: more than {MAX_COLS} columns")
            if header.count("") > 1:
                raise UserError(f"{clip(path)}: more than one column has no name in the header; name them so no data is lost")
            names = [h for h in header if h]
            dup = sorted({h for h in names if names.count(h) > 1})
            if dup:
                raise UserError(f"{clip(path)}: the column name \"{clip(dup[0], 80)}\" appears more than once; rename one so no data is lost")
            seen = 1
            continue
        seen += 1
        if len(out) >= MAX_ROWS:
            raise UserError(f"{path}: more than {MAX_ROWS} rows, split the file")
        cells += len(header)
        if cells > MAX_CELLS:
            raise UserError(f"{path}: more than {MAX_CELLS} cells, split the file")
        r = list(r) + [""] * (len(header) - len(r))
        vals = [c.strip() for c in r]
        chars += sum(len(v) for v in vals)
        if chars > MAX_DATA_MB * 1024 * 1024:
            raise UserError(f"{clip(path)}: more than {MAX_DATA_MB} MB of text in the cells, split the file")
        d = dict(zip(header, vals))
        d["\x00row"] = seen
        out.append(d)
    if header is None:
        raise UserError(f"{path}: file is empty")
    return header, out


def read_header(path):
    for r in iter_rows(path):
        if any(c.strip() for c in r):
            return [h.strip() for h in r]
    raise UserError(f"{path}: file is empty")


def load_map(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        raise UserError(f"cannot read map file {clip(path)}: {clip(e)}")
    if not isinstance(m, dict):
        raise UserError(f"map file {path}: top level must be a JSON object")
    return m


def map_get(m, path, *keys, kind=dict):
    """Fetch m[k1][k2]... with a clear error. Checks the final type."""
    cur = m
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            raise UserError(f'map file {path}: missing key "{"/".join(keys)}"')
        cur = cur[k]
    if not isinstance(cur, kind):
        raise UserError(f'map file {path}: "{"/".join(keys)}" must be a {kind.__name__}')
    return cur


def need(header, name, what, path):
    if name not in header:
        raise UserError(f'{clip(path)}: column "{clip(name, 80)}" ({what}) not found. Columns present: {clip(", ".join(header), 400)}')


# ---------- value helpers ----------
_CUR = {"egp", "le", "l.e", "l.e.", "sar", "sr", "usd", "aed", "eur", "gbp", "kwd", "qar", "bhd", "omr", "jod",
        "\u062c\u0646\u064a\u0647", "\u062c.\u0645", "\u062c.\u0645.", "\u0631.\u0633", "\u0631.\u0633.", "\u0631\u064a\u0627\u0644",
        "\u062f\u0631\u0647\u0645", "\u062f.\u0625"}
_LAB = r"[^\W\d_]+(?:\.[^\W\d_]+)*\.?"
_SP = "[ \u202f\u2009\u00a0]"
_WHOLE = re.compile(r"^(?:(?P<pre>" + _LAB + r")\s*)?(?P<open>[-(]?)\s*(?P<num>\d{1,3}(?:" + _SP + r"\d{3})+(?P<dec>[.,]\d{1,2})?)\s*\)?(?:\s*(?P<post>" + _LAB + r"))?$")


def _join_groups(s):
    """Join space-grouped thousands ("1 234,50", "EGP 1 234") only when the whole cell is that one number plus
    at most one known currency label. Anything else ("#12 150", "12 100 pcs", "Qty 2 100") stays as separate
    numbers and is unreadable. A bare group with no label and no decimals whose first group has 2-3 digits
    ("100 200", "10 100") is ambiguous with two numbers, so it is also left unreadable."""
    m = _WHOLE.match(s.strip())
    if not m:
        return s
    labs = [x for x in (m.group("pre"), m.group("post")) if x]
    if len(labs) > 1 or any(x.lower() not in _CUR for x in labs):
        return s
    first = re.match(r"\d+", m.group("num")).group(0)
    if not labs and not m.group("dec") and len(first) > 1:
        return s
    return m.group(0).replace(m.group("num"), re.sub(_SP, "", m.group("num")))


def num(s):
    """Parse a money-like string. Returns Decimal or None.
    "(500)" is negative; the Unicode minus (U+2212) and dashes are read as "-".
    One currency label is ignored ("EGP 100", "100 \u062c.\u0645", "EGP.1000"); a cell holding two
    separate numbers ("Qty 2 Total 100", "1 \u062c.\u0645 000") is unreadable and returns None, never a guess."""
    if s is None:
        return None
    s = str(s).translate(AR).strip()
    if re.search(r"\d\s*[^\d\s.,()+-]\s*[+-]?\s*\d|0[xX]|_", s):
        return None   # any letter or symbol between digits ("1e3", fullwidth "1ｅ3", Cyrillic "1е3", "2\u00d7 3", "0x10") or "_" ("1_000") is not a money amount
    s = s.replace("\u2212", "-").replace("\u2012", "-").replace("\u2013", "-").replace("\u2014", "-")
    neg = bool(re.match(r"^[^\d()]*\(.*\)[^\d()]*$", s))
    if re.search(r"(?<![^\W\d_])(?:CR|DR)(?![^\W\d_])", s, re.I):
        return None   # any credit/debit marker ("50 CR", "CR 50") changes the sign: unreadable, not guessed
    s = _join_groups(s)
    s = re.sub(r"[^\W\d_]+(?:\.[^\W\d_]+)*\.?", " ", s)  # label runs: letters with attached . or , ("EGP.", "\u0631.\u0633")
    s = re.sub(r"[^\d\s.,()+-]", " ", s)            # any other stray symbol
    neg = neg or "-" in s
    toks = [t for t in s.split() if re.search(r"\d", t)]
    if len(toks) != 1:
        return None   # zero or two-plus separate numbers: unreadable
    s = toks[0].replace("(", "").replace(")", "").lstrip("+")
    if not s or s in "-.,":
        return None
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{1,2}$", s) else s.replace(",", "")
    try:
        v = Decimal(s)
    except InvalidOperation:
        return None
    if not v.is_finite():
        return None
    return -abs(v) if neg else v


def key(s):
    """Normalise an order reference: Arabic digits to ASCII, keep the letters so different prefixes never merge.
    A reference that is just one number ("1001", "1001.0", "1,001") is used whole."""
    s = str(s).translate(AR).strip()
    if re.fullmatch(r"\d[\d,]*(\.0+)?", s):
        return s.split(".")[0].replace(",", "").lstrip("0") or "0"
    s = re.sub(r"\.0+$", "", s)  # float-ized reference such as "INV-1001.0"
    letters = re.sub(r"[\d\s\-_/#.]", "", s).casefold()
    m = re.findall(r"\d+", s)
    if not m:
        return s.casefold()
    # letters distinguish AB12 from ZX12; every digit group is kept, so 100-2001 never meets 555-2001;
    # a punctuation-only prefix ("#1001") means nothing
    digits = "|".join(g.lstrip("0") or "0" for g in m)
    return letters + "|" + digits if letters else digits


SAFE_CELLS = True  # --raw turns this off
_NUMLIKE = re.compile(r"^[-+]?[\d.,]+$")


def safe_cell(v):
    """Stop spreadsheets from running a cell as a formula: prefix an apostrophe when
    it starts with = + - @ (or tab / CR) and is not a plain number."""
    if isinstance(v, str) and v and v[0] in "=+-@\t\r" and not _NUMLIKE.match(v.translate(AR)):
        return "'" + v
    return v


def _open_out(path, encoding="utf-8-sig"):
    """Open an output file without following a symlink swapped in after the guard (no-op where unsupported)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    return os.fdopen(os.open(path, flags, 0o666), "w", newline="", encoding=encoding)


def write_csv(path, header, rows):
    with _open_out(path) as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (safe_cell(v) if SAFE_CELLS else v) for k, v in r.items()})


# ---------- recon ----------
KINDS = ["missing_reference", "duplicate_order", "ambiguous_ref", "cancelled_but_collected", "delivered_not_paid", "missing_from_statement", "unknown_in_statement", "short_collection",
         "over_collection", "fee_above_rate", "return_fee_on_delivered", "status_conflict",
         "duplicate_line", "net_mismatch", "unreadable_amount"]
D0 = Decimal("0")


def _bad(raw):
    """Why an amount cell could not be used: a blank is unknown, never treated as 0."""
    return "is blank, so its value is unknown (not treated as 0)" if not str(raw).strip() else "is not a number"


def _words(lst):
    return {str(x).strip().lower() for x in lst}


def _get(row, col):
    return row.get(col, "") if col else ""


def refuse_overwrite(out_path, input_paths):
    """Refuse to write out_path when it is an input file, a hard link to one, or any symlink."""
    for inp in input_paths:
        if os.path.normcase(os.path.realpath(out_path)) == os.path.normcase(os.path.realpath(inp)):
            raise UserError(f"the output file {clip(out_path)} is your input file {clip(inp)}; choose a different --out folder so nothing is overwritten")
        try:
            if os.path.samefile(out_path, inp):
                raise UserError(f"the output file {clip(out_path)} is your input file {clip(inp)} (hard link); choose a different --out folder")
        except OSError:
            pass
    if os.path.islink(out_path):
        raise UserError(f"{clip(out_path)}: a symlink already exists there; refusing to write through it")


def recon(a):
    m = load_map(a.map)
    oc = map_get(m, a.map, "orders")
    sc_ = map_get(m, a.map, "statement")
    for f in ("id", "total"):
        map_get(m, a.map, "orders", f, kind=str)
    for f in ("ref", "collected"):
        map_get(m, a.map, "statement", f, kind=str)
    for blk, names in (("orders", ("status", "zone")), ("statement", ("status", "shipping_fee", "cod_fee", "net"))):
        for n in names:
            if n in m[blk]:
                map_get(m, a.map, blk, n, kind=str)
    try:
        tol = Decimal(str(m.get("tolerance", "0.01")))
        if not tol.is_finite() or tol < 0:
            raise InvalidOperation
    except InvalidOperation:
        raise UserError(f'map file {a.map}: "tolerance" must be a number like 0.01')
    for k in ("sent_statuses", "delivered_statuses", "returned_statuses", "cancelled_statuses"):
        if k in m:
            map_get(m, a.map, k, kind=list)
    store_sent = _words(m.get("sent_statuses", ["shipped", "delivered", "تم الشحن", "تم التسليم"]))
    store_deliv = _words(m.get("store_delivered_statuses", m.get("delivered_statuses", ["delivered", "تم التسليم"])))
    store_cancel = _words(m.get("cancelled_statuses", ["cancelled", "ملغي"]))
    c_deliv = _words(m.get("delivered_statuses", ["delivered", "تم التسليم"]))
    c_ret = _words(m.get("returned_statuses", ["returned", "return", "مرتجع"]))
    rates = {}
    if getattr(a, "rates", None):
        rates = map_get(load_map(a.rates), a.rates, "shipping_fee_by_zone")
        try:
            rates = {str(k).strip().lower(): Decimal(str(v)) for k, v in rates.items()}
        except InvalidOperation:
            raise UserError(f"rates file {a.rates}: every fee must be a number")
        for z, v in rates.items():
            if not v.is_finite() or v < 0:
                raise UserError(f'rates file {a.rates}: fee for zone "{clip(z, 60)}" must be a number of zero or more')

    del WARNINGS[:]
    oh, orders = read_table(a.orders)
    sh, lines = read_table(a.statement)
    need(oh, oc["id"], "order id or waybill number", a.orders)
    need(oh, oc["total"], "amount to collect", a.orders)
    need(sh, sc_["ref"], "waybill or order reference", a.statement)
    need(sh, sc_["collected"], "amount collected", a.statement)
    for blk, hdr, path in ((oc, oh, a.orders), (sc_, sh, a.statement)):
        for n in ("status", "zone", "shipping_fee", "cod_fee", "net"):
            if n in blk:
                need(hdr, blk[n], n, path)

    F = []
    notes = {}
    unsure = set()   # keys whose rows cannot be told apart: reported, never calculated against a guess
    by_order, dup_orders, by_line, raws_o, raws_l = {}, [], {}, {}, {}
    for o in orders:
        if not o[oc["id"]].strip():
            dup_orders.append(("missing_reference", o, None, "order has no id or waybill number, it cannot be matched"))
            continue
        k = key(o[oc["id"]])
        raws_o.setdefault(k, set()).add(o[oc["id"]].strip())
        if k in by_order:
            dup_orders.append(("duplicate_order", o, None, f"same id as order row {by_order[k][ROW]}, amounts for this id were not checked"))
            unsure.add(k)
        else:
            by_order[k] = o
    for ln in lines:
        if not ln[sc_["ref"]].strip():
            dup_orders.append(("missing_reference", None, ln, "statement line has no shipment reference, it cannot be matched"))
            continue
        kk = key(ln[sc_["ref"]])
        raws_l.setdefault(kk, set()).add(ln[sc_["ref"]].strip())
        by_line.setdefault(kk, []).append(ln)
    # One key from different spellings inside one file is a real ambiguity: maybe one shipment typed
    # two ways, maybe two different ones. Flag it; cross-file spelling differences are normal.
    for k, rs in raws_o.items():
        if len(rs) > 1:
            unsure.add(k)
            dup_orders.append(("ambiguous_ref", by_order.get(k), None,
                               "different order references land on one key: " + ", ".join(sorted(rs)[:4])))
    for k, rs in raws_l.items():
        if len(rs) > 1:
            unsure.add(k)
            dup_orders.append(("ambiguous_ref", None, (by_line.get(k) or [None])[0],
                               "different statement references land on one key: " + ", ".join(sorted(rs)[:4])))

    def add(kind, o, ln, detail, amount=D0):
        F.append({
            "finding": kind,
            "ref": clip(o[oc["id"]] if o else ln[sc_["ref"]], 80),
            "order_row": o["\x00row"] if o else "",
            "order_total": clip(o[oc["total"]], 80) if o else "",
            "order_status": clip(_get(o, oc.get("status")), 80) if o else "",
            "statement_row": ln["\x00row"] if ln else "",
            "collected": clip(ln[sc_["collected"]], 80) if ln else "",
            "courier_status": clip(_get(ln, sc_.get("status")), 80) if ln else "",
            "money_at_stake": f"{amount:.2f}" if amount else "",
            "detail": clip(detail, 400),
        })

    def stat(ln):
        return _get(ln, sc_.get("status")).strip().lower()

    for kind, o, ln, d in dup_orders:
        add(kind, o, ln, d)
    for k, o in by_order.items():
        st = _get(o, oc.get("status")).strip().lower()
        got = by_line.get(k, [])
        if st in store_cancel:
            for ln in got:
                c = num(ln[sc_["collected"]])
                if c is not None and c > 0:
                    add("cancelled_but_collected", o, ln, f"order is cancelled in the store but the courier collected {c}", c)
            continue
        ot = num(o[oc["total"]])
        if ot is None:
            add("unreadable_amount", o, None, f'order amount "{clip(o[oc["total"]])}" {_bad(o[oc["total"]])}')
        if not got:
            if st in store_sent or st in store_deliv:
                add("delivered_not_paid" if st in store_deliv else "missing_from_statement", o, None,
                    "store says " + ("delivered" if st in store_deliv else "sent (may still be in transit)") + ", no line in the courier statement",
                    ot or D0)
            continue
        if len(got) > 1:
            add("duplicate_line", o, got[0], f"{len(got)} statement lines for one shipment (rows "
                + ", ".join(str(g["\x00row"]) for g in got) + "); amounts were not checked, decide which line is right first")
            unsure.add(k)
        if k in unsure:
            continue   # several candidates: do not calculate against the first one
        for ln in got[:1]:
            cs = stat(ln)
            col = num(ln[sc_["collected"]])
            if col is None:
                add("unreadable_amount", o, ln, f'collected "{clip(ln[sc_["collected"]])}" {_bad(ln[sc_["collected"]])}')
                continue
            if cs in c_ret and st in store_deliv:
                add("status_conflict", o, ln, "store says delivered, courier says returned", ot or D0)
            elif cs in c_deliv and st not in store_deliv and st:
                add("status_conflict", o, ln, f'courier says delivered, store status is "{clip(st, 60)}"')
            if cs in c_deliv and ot is not None:
                if col < ot - tol:
                    add("short_collection", o, ln, f"to collect {ot}, courier collected {col}", ot - col)
                elif col > ot + tol:
                    add("over_collection", o, ln, f"to collect {ot}, courier collected {col}", col - ot)
            fee_raw = _get(ln, sc_.get("shipping_fee")).strip()
            fee = num(fee_raw) if fee_raw else None
            if fee_raw and fee is None:
                add("unreadable_amount", o, ln, f'shipping fee "{clip(fee_raw)}" is not a number')
            if cs in c_ret and fee and st in store_deliv:
                add("return_fee_on_delivered", o, ln, f"return fee {fee} charged on an order the store shows as delivered", fee)
            if rates and fee is not None and oc.get("zone"):
                z = _get(o, oc["zone"]).strip().lower()
                if z not in rates:
                    notes[z] = notes.get(z, 0) + 1
                elif fee > rates[z] + tol:
                    add("fee_above_rate", o, ln, f'zone "{clip(z, 60)}": fee {fee}, contract rate {rates[z]}', fee - rates[z])
            if sc_.get("net") and sc_.get("shipping_fee") and sc_.get("cod_fee"):
                net = num(ln[sc_["net"]])
                cod_raw = _get(ln, sc_.get("cod_fee")).strip()
                cod = num(cod_raw) if cod_raw else None
                if cod is None and not cod_raw:
                    pass   # blank COD fee is unknown, not 0: no net check for this line
                elif cod is None:
                    add("unreadable_amount", o, ln, f'cod fee "{clip(cod_raw)}" is not a number, net check skipped')
                elif net is not None and fee is not None and cs in c_deliv and abs(net - (col - fee - cod)) > tol:
                    add("net_mismatch", o, ln, f"collected {col} - fees {fee + cod} = {col - fee - cod}, statement net {net}",
                        abs(net - (col - fee - cod)))
    for k, lst in by_line.items():
        if k not in by_order:
            for ln in lst[:1]:
                add("unknown_in_statement", None, ln, "shipment is not in your orders file")

    os.makedirs(a.out, exist_ok=True)
    for name in ("findings.csv", "summary.md"):
        refuse_overwrite(os.path.join(a.out, name), [a.orders, a.statement])
    H = ["finding", "ref", "order_row", "order_total", "order_status", "statement_row", "collected", "courier_status",
         "money_at_stake", "detail"]
    write_csv(os.path.join(a.out, "findings.csv"), H, F)
    counts, money = {}, {}
    for f in F:
        counts[f["finding"]] = counts.get(f["finding"], 0) + 1
        if f["money_at_stake"]:
            money[f["finding"]] = money.get(f["finding"], D0) + Decimal(f["money_at_stake"])
    lines_ = ["# COD statement check", "",
              f"Orders read: {len(orders)}. Statement lines read: {len(lines)}. Findings: {len(F)}.", ""]
    if not rates:
        lines_ += ["Note: no rate card given, so fees were not compared with your contract.", ""]
    if sc_.get("net") and sc_.get("shipping_fee") and not sc_.get("cod_fee"):
        lines_ += ["Note: no COD-fee column was mapped, so the net check was skipped (it cannot be done without the COD fee). "
                   "Map cod_fee if your statement has one to turn it on.", ""]
    for w in WARNINGS:
        lines_ += ["Warning: " + w, ""]
    lines_ += ["| finding | rows | money involved |", "|---|---|---|"]
    for k in KINDS:
        if k in counts:
            lines_.append(f"| {k} | {counts[k]} | {money[k]:.2f} |" if k in money else f"| {k} | {counts[k]} | |")
    if notes:
        lines_ += ["", "Notes:"] + [f'- zone "{clip(z, 60)}" is not in the rate card ({n} shipments), fee not checked' for z, n in sorted(notes.items())]
    lines_ += ["", "Money involved is the amount that may be owed to you or wrongly charged, per row. It is not added across",
               "findings because one order can appear in more than one. Row numbers count rows that have data (header is row 1); empty rows are skipped, so a number can be lower than the Excel row.",
               "This lists differences only. Check each row with the courier before claiming anything.", ""]
    with _open_out(os.path.join(a.out, "summary.md"), encoding="utf-8") as f:
        f.write("\n".join(lines_))
    for w in WARNINGS:
        print("warning:", w, file=sys.stderr)
    print("\n".join(lines_))
    return F


def main(argv=None):
    p = argparse.ArgumentParser(prog="codcheck", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    sp = p.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("recon")
    r.add_argument("--orders", required=True); r.add_argument("--statement", required=True)
    r.add_argument("--map", required=True); r.add_argument("--out", required=True)
    r.add_argument("--rates", help="JSON file with the contract shipping fee per zone")
    r.add_argument("--raw", action="store_true", help="do not prefix formula-like cells (default prefixes them with an apostrophe)")
    a = p.parse_args(argv)
    global SAFE_CELLS
    SAFE_CELLS = not a.raw
    try:
        recon(a)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        print(f"error: unexpected problem with the input or map file ({type(e).__name__}: {e})", file=sys.stderr)
        return 2
    except UserError as e:
        print("error:", e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
