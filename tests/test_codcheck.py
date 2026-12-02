import re, csv, io, json, os, sys, tempfile, unittest, zipfile
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import codcheck as cc

ROOT = os.path.join(os.path.dirname(__file__), "..")
S = lambda *p: os.path.join(ROOT, *p)


def LJ(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def WJ(p, o):
    Path(p).write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")


def rd(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def run(d, orders, statement, mapfile=None, rates=True, extra=()):
    argv = ["recon", "--orders", orders, "--statement", statement, "--map", mapfile or S("examples/map.json"), "--out", d]
    if rates:
        argv += ["--rates", S("examples/rates.json")]
    return cc.main(argv + list(extra))


class Sample(unittest.TestCase):
    def go(self, **kw):
        d = tempfile.mkdtemp()
        self.assertEqual(run(d, S("sample/orders.csv"), S("sample/courier_statement.csv"), **kw), 0)
        return rd(d + "/findings.csv")

    def test_each_planted_problem_found_once(self):
        kinds = sorted(f["finding"] for f in self.go())
        self.assertEqual(kinds, sorted(["delivered_not_paid", "missing_from_statement", "unknown_in_statement", "short_collection",
                                        "over_collection", "fee_above_rate", "return_fee_on_delivered", "status_conflict",
                                        "duplicate_line", "net_mismatch"]))

    def test_money_values(self):
        got = {f["finding"]: f["money_at_stake"] for f in self.go()}
        self.assertEqual(got["short_collection"], "150.00")
        self.assertEqual(got["over_collection"], "60.00")
        self.assertEqual(got["fee_above_rate"], "20.00")
        self.assertEqual(got["net_mismatch"], "17.00")
        self.assertEqual(got["delivered_not_paid"], "900.00")

    def test_cancelled_order_ignored(self):
        self.assertFalse([f for f in self.go() if f["ref"] == "BW5110"])

    def test_no_rates_means_no_fee_findings(self):
        self.assertNotIn("fee_above_rate", {f["finding"] for f in self.go(rates=False)})

    def test_returned_with_return_fee_is_clean(self):
        self.assertEqual(len([f for f in self.go() if f["ref"] in ("BW5001", "BW5002", "BW5003")]), 0)

    def test_summary_says_no_rate_card(self):
        d = tempfile.mkdtemp()
        run(d, S("sample/orders.csv"), S("sample/courier_statement.csv"), rates=False)
        self.assertIn("no rate card", Path(d, "summary.md").read_text(encoding="utf-8"))

    def test_arabic_digits_and_prefix_match(self):
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nBW٠٠١٢,x,Cairo,\u0661\u0662\u0663\u066b\u0665\u0660,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\nBW12,delivered,123.50,35,1.24,87.26\n", encoding="utf-8")
        self.assertEqual(run(d, d + "/o.csv", d + "/s.csv"), 0)
        self.assertEqual(rd(d + "/findings.csv"), [])

    def test_different_prefixes_never_merge(self):
        # Pally: AB12 and ZX12 both became "12". A different-prefix line must not match.
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nAB12,x,Cairo,100,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\nZX12,delivered,100,35,1,64\n", encoding="utf-8")
        self.assertEqual(run(d, d + "/o.csv", d + "/s.csv"), 0)
        kinds = {f["finding"] for f in rd(d + "/findings.csv")}
        self.assertIn("unknown_in_statement", kinds)
        self.assertIn("delivered_not_paid", kinds)

    def test_multi_group_refs_never_merge(self):
        # cyber: "100-2001" and "555-2001" both keyed to "|2001". Every digit group is kept now.
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\n100-2001,x,Cairo,100,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\n555-2001,delivered,100,35,1,64\n", encoding="utf-8")
        self.assertEqual(run(d, d + "/o.csv", d + "/s.csv"), 0)
        kinds = {f["finding"] for f in rd(d + "/findings.csv")}
        self.assertIn("unknown_in_statement", kinds)
        self.assertIn("delivered_not_paid", kinds)
        self.assertEqual(cc.key("100-2001"), "100|2001")
        self.assertEqual(cc.key("INV-1001"), cc.key("inv 1001"))

    def test_same_key_different_spelling_is_flagged_ambiguous(self):
        # two statement lines with different spellings of one key: flagged, not silently merged
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nBW12,x,Cairo,100,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\nBW12,delivered,100,35,1,64\nBW 12,delivered,100,35,1,64\n", encoding="utf-8")
        self.assertEqual(run(d, d + "/o.csv", d + "/s.csv"), 0)
        kinds = {f["finding"] for f in rd(d + "/findings.csv")}
        self.assertIn("ambiguous_ref", kinds)

    def test_output_never_overwrites_input(self):
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nAB12,x,Cairo,100,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\nAB12,delivered,100,35,1,64\n", encoding="utf-8")
        os.link(d + "/o.csv", d + "/findings.csv")  # hard link attack on the output path
        self.assertEqual(run(d, d + "/o.csv", d + "/s.csv"), 2)
        self.assertEqual(Path(d + "/o.csv").read_text(encoding="utf-8"),
                         "waybill,order_date,city,cod_amount,store_status\nAB12,x,Cairo,100,delivered\n")

    def test_first_sheet_is_tab_order_not_filename_order(self):
        d = tempfile.mkdtemp()
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        rel = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
        rid = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        def sheet(rows_xml):
            return f"<worksheet {ns}><sheetData>{rows_xml}</sheetData></worksheet>"
        hdr = "".join(f'<c r="{c}1" t="inlineStr"><is><t>{v}</t></is></c>'
                      for c, v in zip("ABCDEF", ["shipment_no", "status", "collected", "shipping_fee", "cod_fee", "net_transfer"]))
        row = "".join(f'<c r="{c}2" t="inlineStr"><is><t>{v}</t></is></c>'
                      for c, v in zip("ABCDEF", ["AB12", "delivered", "100", "35", "1", "64"]))
        p = d + "/s.xlsx"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("xl/workbook.xml", f'<workbook {ns} {rid}><sheets>'
                       '<sheet name="First" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships {rel}>'
                       '<Relationship Id="rId1" Target="worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>WRONG</t></is></c></row>'))
            z.writestr("xl/worksheets/sheet2.xml", sheet(f'<row r="1">{hdr}</row><row r="2">{row}</row>'))
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nAB12,x,Cairo,100,delivered\n", encoding="utf-8")
        self.assertEqual(run(d, d + "/o.csv", p), 0)
        self.assertEqual(rd(d + "/findings.csv"), [])

    def test_missing_column_clear_error(self):
        m = LJ(S("examples/map.json")); m["statement"]["collected"] = "nope"
        d = tempfile.mkdtemp(); WJ(d + "/m.json", m)
        self.assertEqual(run(d, S("sample/orders.csv"), S("sample/courier_statement.csv"), mapfile=d + "/m.json"), 2)

    def test_unreadable_amount(self):
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\nBW1,x,Cairo,ask,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\nBW1,delivered,n/a,35,1,0\n", encoding="utf-8")
        run(d, d + "/o.csv", d + "/s.csv")
        self.assertEqual({f["finding"] for f in rd(d + "/findings.csv")}, {"unreadable_amount"})

    def test_xlsx_input(self):
        d = tempfile.mkdtemp()
        with open(S("sample/orders.csv"), encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        strings, cells = [], []
        for ri, row in enumerate(rows, 1):
            cs = ""
            for ci, v in enumerate(row):
                if v not in strings:
                    strings.append(v)
                cs += f'<c r="{chr(65+ci)}{ri}" t="s"><v>{strings.index(v)}</v></c>'
            cells.append(f'<row r="{ri}">{cs}</row>')
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        with zipfile.ZipFile(d + "/o.xlsx", "w") as z:
            z.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
            z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>" + "".join(cells) + "</sheetData></worksheet>")
        self.assertEqual(run(d, d + "/o.xlsx", S("sample/courier_statement.csv")), 0)
        self.assertEqual(len(rd(d + "/findings.csv")), 10)


class Safety(unittest.TestCase):
    def test_formula_cells_prefixed_and_raw_flag(self):
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\n1,x,Cairo,10,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text('shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\n1,delivered,10,35,0,-25\n=CMD(),delivered,5,1,0,4\n', encoding="utf-8")
        run(d, d + "/o.csv", d + "/s.csv")
        refs = {f["ref"] for f in rd(d + "/findings.csv")}
        self.assertIn("'=CMD()", refs)
        run(d, d + "/o.csv", d + "/s.csv", extra=["--raw"])
        self.assertIn("=CMD()", {f["ref"] for f in rd(d + "/findings.csv")})

    def test_long_values_clipped(self):
        d = tempfile.mkdtemp()
        Path(d + "/o.csv").write_text("waybill,order_date,city,cod_amount,store_status\n1,x,Cairo," + "9" * 5000 + "x,delivered\n", encoding="utf-8")
        Path(d + "/s.csv").write_text("shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\n1,delivered,10,35,0,0\n", encoding="utf-8")
        run(d, d + "/o.csv", d + "/s.csv")
        for f in rd(d + "/findings.csv"):
            self.assertLess(len(f["detail"]), 450)

    def test_bad_maps_exit_2(self):
        base = LJ(S("examples/map.json"))
        cases = [{k: v for k, v in base.items() if k != "orders"}, {**base, "orders": {"id": "waybill"}}, {**base, "tolerance": "abc"},
                 {**base, "tolerance": "NaN"}, {**base, "returned_statuses": "x"}, [1]]
        for i, m in enumerate(cases):
            d = tempfile.mkdtemp(); WJ(d + "/m.json", m)
            self.assertEqual(run(d, S("sample/orders.csv"), S("sample/courier_statement.csv"), mapfile=d + "/m.json"), 2, i)

    def test_bad_rates_file(self):
        d = tempfile.mkdtemp()
        WJ(d + "/r.json", {"shipping_fee_by_zone": {"Cairo": "abc"}})
        self.assertEqual(cc.main(["recon", "--orders", S("sample/orders.csv"), "--statement", S("sample/courier_statement.csv"),
                                  "--map", S("examples/map.json"), "--rates", d + "/r.json", "--out", d]), 2)
        WJ(d + "/r2.json", {"nothing": 1})
        self.assertEqual(cc.main(["recon", "--orders", S("sample/orders.csv"), "--statement", S("sample/courier_statement.csv"),
                                  "--map", S("examples/map.json"), "--rates", d + "/r2.json", "--out", d]), 2)


class Caps(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.keep = (cc.MAX_ROWS, cc.MAX_CELLS, cc.MAX_PART_MB, cc.MAX_FILE_MB)

    def tearDown(self):
        cc.MAX_ROWS, cc.MAX_CELLS, cc.MAX_PART_MB, cc.MAX_FILE_MB = self.keep

    def err(self, path):
        with self.assertRaises(cc.UserError) as cm:
            cc.read_table(path)
        return str(cm.exception)

    def raw_xlsx(self, name, sheet, sst=None):
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        p = self.d + "/" + name
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            if sst is not None:
                z.writestr("xl/sharedStrings.xml", sst)
            z.writestr("xl/worksheets/sheet1.xml", sheet.replace("NS", ns))
        return p

    def test_zip_bomb_part_refused(self):
        row = '<row r="1"><c r="A1" t="inlineStr"><is><t>' + "a" * 1000 + "</t></is></c></row>"
        p = self.raw_xlsx("bomb.xlsx", "<worksheet NS><sheetData>" + row * 3000 + "</sheetData></worksheet>")
        self.assertLess(os.path.getsize(p), 100000)
        cc.MAX_PART_MB = 1
        self.assertIn("after unzipping", self.err(p))

    def test_actual_bytes_counted_not_header(self):
        row = '<row r="1"><c r="A1" t="inlineStr"><is><t>' + "a" * 1000 + "</t></is></c></row>"
        p = self.raw_xlsx("b2.xlsx", "<worksheet NS><sheetData>" + row * 3000 + "</sheetData></worksheet>")
        cc.MAX_PART_MB = 0.002
        self.assertTrue(self.err(p))

    def test_row_cap(self):
        Path(self.d + "/r.csv").write_text("a,b\n" + "1,2\n" * 50, encoding="utf-8")
        cc.MAX_ROWS = 10
        self.assertIn("more than 10 rows", self.err(self.d + "/r.csv"))

    def test_cell_cap(self):
        Path(self.d + "/c.csv").write_text("a,b,c\n" + "1,2,3\n" * 50, encoding="utf-8")
        cc.MAX_CELLS = 30
        self.assertIn("cells", self.err(self.d + "/c.csv"))

    def test_file_size_cap(self):
        Path(self.d + "/f.csv").write_text("a\n" + "x\n" * 2000, encoding="utf-8")
        cc.MAX_FILE_MB = 0.001
        self.assertIn("larger than", self.err(self.d + "/f.csv"))

    def test_huge_csv_field(self):
        Path(self.d + "/h.csv").write_text("a,b\n" + "x" * 200000 + ",1\n", encoding="utf-8")
        self.assertIn("CSV problem", self.err(self.d + "/h.csv"))

    def test_too_many_columns_ref(self):
        p = self.raw_xlsx("w.xlsx", '<worksheet NS><sheetData><row r="1"><c r="ZZZ1" t="inlineStr"><is><t>x</t></is></c></row></sheetData></worksheet>')
        self.assertIn("columns", self.err(p))

    def test_cell_without_ref_ok(self):
        p = self.raw_xlsx("n.xlsx", '<worksheet NS><sheetData><row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row><row><c><v>1</v></c><c><v>2</v></c></row></sheetData></worksheet>')
        h, rows = cc.read_table(p)
        self.assertEqual((h, rows[0]["b"]), (["a", "b"], "2"))

    def test_sst_index_out_of_range_and_non_numeric(self):
        sst = '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>a</t></si></sst>'
        for bad in ("5", "x", "-1"):
            p = self.raw_xlsx("s.xlsx", f'<worksheet NS><sheetData><row r="1"><c r="A1" t="s"><v>{bad}</v></c></row></sheetData></worksheet>', sst)
            self.assertIn("damaged", self.err(p), bad)

    def test_broken_xml_and_not_zip(self):
        p = self.raw_xlsx("x.xlsx", "<worksheet><sheetData><row>")
        self.assertIn("damaged", self.err(p))
        Path(self.d + "/z.xlsx").write_bytes(b"not a zip")
        self.assertIn("not a valid", self.err(self.d + "/z.xlsx"))

    def test_doctype_refused(self):
        p = self.raw_xlsx("d.xlsx", '<!DOCTYPE x [<!ENTITY a "aaaa">]><worksheet NS><sheetData/></worksheet>')
        self.assertIn("DOCTYPE", self.err(p))

    def test_utf16_csv_with_bom(self):
        Path(self.d + "/u.csv").write_bytes("a,b\nمرحبا,2\n".encode("utf-16"))
        h, rows = cc.read_table(self.d + "/u.csv")
        self.assertEqual(rows[0]["a"], "مرحبا")

    def test_nul_bytes_refused(self):
        Path(self.d + "/n.csv").write_bytes(b"a,b\n1\x00,2\n")
        self.assertIn("binary", self.err(self.d + "/n.csv"))

    def test_cp1256_late_bad_byte_no_duplicate_rows(self):
        body = "a,b\n" + "1,2\n" * 20000 + "مرحبا,3\n"
        Path(self.d + "/l.csv").write_bytes(body.encode("cp1256"))
        h, rows = cc.read_table(self.d + "/l.csv")
        self.assertEqual(len(rows), 20001)
        self.assertEqual(rows[-1]["a"], "مرحبا")

    def test_header_reader_shares_logic(self):
        Path(self.d + "/t.csv").write_bytes("اسم;سعر\n".encode("cp1256"))
        self.assertEqual(cc.read_header(self.d + "/t.csv"), ["اسم", "سعر"])
        Path(self.d + "/e.csv").write_text("", encoding="utf-8")
        with self.assertRaises(cc.UserError):
            cc.read_header(self.d + "/e.csv")



O = "waybill,order_date,city,cod_amount,store_status\n"
L = "shipment_no,status,collected,shipping_fee,cod_fee,net_transfer\n"


def case(orders_rows, line_rows, rates=True):
    d = tempfile.mkdtemp()
    Path(d + "/o.csv").write_text(O + orders_rows, encoding="utf-8")
    Path(d + "/s.csv").write_text(L + line_rows, encoding="utf-8")
    rc = run(d, d + "/o.csv", d + "/s.csv", rates=rates)
    return rc, rd(d + "/findings.csv"), Path(d, "summary.md").read_text(encoding="utf-8")


class V011(unittest.TestCase):
    def test_m1_cancelled_but_collected(self):
        _, f, _ = case("1,x,Cairo,700,cancelled\n", "1,delivered,700,35,7,658\n")
        self.assertEqual([(x["finding"], x["money_at_stake"]) for x in f], [("cancelled_but_collected", "700.00")])

    def test_m1_cancelled_with_zero_collected_is_clean(self):
        _, f, _ = case("1,x,Cairo,700,cancelled\n", "1,returned,0,17.5,0,-17.5\n")
        self.assertEqual(f, [])

    def test_m2_duplicate_order(self):
        _, f, _ = case("1,x,Cairo,100,delivered\n1,x,Cairo,999,delivered\n", "1,delivered,100,35,1,64\n")
        self.assertEqual([x["finding"] for x in f], ["duplicate_order"])
        self.assertIn("row 2", f[0]["detail"])

    def test_m3_negative_forms(self):
        for s, want in [("(500)", "-500"), ("\u2212500", "-500"), ("-500", "-500"), ("SAR (1,299.00)", "-1299.00"),
                        ("\u2013 5", "-5"), ("500", "500")]:
            self.assertEqual(cc.num(s), Decimal(want), s)
        for s in ["NaN", "Infinity", "(", "()"]:
            self.assertIsNone(cc.num(s), s)

    def test_m3_negative_collected_is_short(self):
        _, f, _ = case("1,x,Cairo,500,delivered\n", "1,delivered,(500),35,0,0\n")
        self.assertIn("short_collection", {x["finding"] for x in f})

    def test_l4_nan_and_negative_rates(self):
        d = tempfile.mkdtemp()
        for bad in ("NaN", "Infinity", "-5"):
            WJ(d + "/r.json", {"shipping_fee_by_zone": {"Cairo": bad}})
            rc = cc.main(["recon", "--orders", S("sample/orders.csv"), "--statement", S("sample/courier_statement.csv"),
                          "--map", S("examples/map.json"), "--rates", d + "/r.json", "--out", d])
            self.assertEqual(rc, 2, bad)

    def test_l5_float_ized_refs(self):
        for ref in ("1001.0", "1001", "1,001"):
            self.assertEqual(cc.key(ref), "1001", ref)
        self.assertEqual(cc.key("BW1001.0"), "bw|1001")  # letters are kept now
        self.assertEqual(cc.key("0"), "0")
        _, f, _ = case("1001,x,Cairo,100,delivered\n", "1001.0,delivered,100,35,1,64\n")
        self.assertEqual(f, [])

    def test_l6_empty_refs(self):
        _, f, _ = case(",x,Cairo,100,delivered\n,x,Cairo,50,delivered\n", ",delivered,100,35,1,64\n,delivered,50,35,1,14\n")
        self.assertEqual([x["finding"] for x in f], ["missing_reference"] * 4)

    def test_info_echoed_columns_clipped(self):
        big = "z" * 3000
        _, f, _ = case(f"1,x,Cairo,100,{big}\n", f"1,{big},100,35,1,64\n")
        for x in f:
            for col in ("order_status", "courier_status", "collected", "order_total", "ref"):
                self.assertLess(len(x[col]), 120)

    def test_info_unreadable_cod_fee_visible(self):
        _, f, _ = case("1,x,Cairo,100,delivered\n", "1,delivered,100,35,abc,64\n")
        self.assertEqual([x["finding"] for x in f], ["unreadable_amount"])
        self.assertIn("cod fee", f[0]["detail"])

    def test_info_unreadable_shipping_fee_visible(self):
        _, f, _ = case("1,x,Cairo,100,delivered\n", "1,delivered,100,n/a,1,64\n")
        self.assertIn("unreadable_amount", {x["finding"] for x in f})

    def test_info_zone_missing_from_rates_noted(self):
        _, f, summary = case("1,x,Mars,100,delivered\n", "1,delivered,100,99,1,0\n")
        self.assertEqual(f, [])
        self.assertIn('zone "mars" is not in the rate card (1 shipments)', summary)


class WorkedExample(unittest.TestCase):
    def test_committed_output_matches_fresh_run(self):
        d = tempfile.mkdtemp()
        run(d, S("sample/orders.csv"), S("sample/courier_statement.csv"))
        for f in ("findings.csv", "summary.md"):
            self.assertEqual(Path(d, f).read_bytes(), Path(S("examples/output"), f).read_bytes(), f)

    def test_readme_numbers(self):
        txt = Path(S("README.md")).read_text(encoding="utf-8")
        for needle in ("69 orders and 68 statement lines", "10 rows"):
            self.assertIn(needle, txt)


class Round4(unittest.TestCase):
    MAP = {"orders": {"id": "id", "total": "total", "status": "st"},
           "statement": {"ref": "ref", "collected": "col", "status": "s", "shipping_fee": "fee", "cod_fee": "cod", "net": "net"}}

    def _go(self, orders, stmt, mp=None):
        import json
        d = tempfile.mkdtemp()
        o, s_, m = d + "/o.csv", d + "/s.csv", d + "/m.json"
        Path(o).write_text(orders, encoding="utf-8"); Path(s_).write_text(stmt, encoding="utf-8")
        Path(m).write_text(json.dumps(mp or self.MAP), encoding="utf-8")
        out = d + "/out"
        rc = cc.main(["recon", "--orders", o, "--statement", s_, "--map", m, "--out", out])
        with open(out + "/findings.csv", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        return rc, rows, Path(out, "summary.md").read_text(encoding="utf-8")

    def test_ambiguous_ref_is_flagged_not_calculated(self):
        rc, rows, _ = self._go("id,total,st\nINV-001-002,100,delivered\n",
                               "ref,col,s,fee,cod,net\nINV-1-2,40,delivered,5,1,34\nINV-001-002,100,delivered,5,1,94\n")
        kinds = {r["finding"] for r in rows}
        self.assertIn("ambiguous_ref", kinds)
        self.assertFalse(kinds & {"short_collection", "over_collection", "net_mismatch", "fee_above_rate"}, rows)

    def test_duplicate_lines_not_calculated_against_first(self):
        rc, rows, _ = self._go("id,total,st\nA1,100,delivered\n",
                               "ref,col,s,fee,cod,net\nA1,40,delivered,5,1,34\nA1,100,delivered,5,1,94\n")
        kinds = {r["finding"] for r in rows}
        self.assertIn("duplicate_line", kinds)
        self.assertNotIn("short_collection", kinds)

    def test_blank_collected_is_unknown_not_zero(self):
        rc, rows, _ = self._go("id,total,st\nA1,100,delivered\n", "ref,col,s,fee,cod,net\nA1,,delivered,5,1,94\n")
        r = [x for x in rows if x["finding"] == "unreadable_amount"]
        self.assertEqual(len(r), 1)
        self.assertIn("unknown", r[0]["detail"])
        self.assertNotIn("short_collection", {x["finding"] for x in rows})

    def test_unmapped_cod_fee_gives_no_false_net_mismatch(self):
        mp = {"orders": self.MAP["orders"], "statement": {k: v for k, v in self.MAP["statement"].items() if k != "cod_fee"}}
        rc, rows, summary = self._go("id,total,st\nA1,100,delivered\n", "ref,col,s,fee,net\nA1,100,delivered,5,90\n", mp)
        self.assertNotIn("net_mismatch", {x["finding"] for x in rows})
        self.assertIn("net check was skipped", summary)

    def test_blank_cod_fee_is_unknown_not_zero(self):
        rc, rows, _ = self._go("id,total,st\nA1,100,delivered\n", "ref,col,s,fee,cod,net\nA1,100,delivered,5,,90\n")
        self.assertNotIn("net_mismatch", {x["finding"] for x in rows})

    def test_uncached_formula_warns_in_summary(self):
        d = tempfile.mkdtemp(); p = d + "/o.xlsx"
        ns = "xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'"
        sheet = (f"<worksheet {ns}><sheetData><row r='1'><c r='A1' t='inlineStr'><is><t>id</t></is></c><c r='B1' t='inlineStr'><is><t>total</t></is></c><c r='C1' t='inlineStr'><is><t>st</t></is></c></row>"
                 "<row r='2'><c r='A2' t='inlineStr'><is><t>A1</t></is></c><c r='B2'><f>50*2</f></c><c r='C2' t='inlineStr'><is><t>delivered</t></is></c></row></sheetData></worksheet>")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", sheet)
        import json
        s_, m, out = d + "/s.csv", d + "/m.json", d + "/out"
        Path(s_).write_text("ref,col,s,fee,cod,net\nA1,100,delivered,5,1,94\n", encoding="utf-8")
        Path(m).write_text(json.dumps(self.MAP), encoding="utf-8")
        self.assertEqual(cc.main(["recon", "--orders", p, "--statement", s_, "--map", m, "--out", out]), 0)
        self.assertIn("no saved result", Path(out, "summary.md").read_text(encoding="utf-8"))


class NumForms(unittest.TestCase):
    _num = staticmethod(cc.num)
    def test_exponent_hex_underscore_are_unreadable(self):
        for bad in ("1e3", "1E+03", "1e-2", "0x10", "0X1F", "1_000", "5 e 3", "1\uff453", "1\u04353", "2\u00d7 3"):
            self.assertIsNone(cc.num(bad), bad)

    def test_label_strip_and_single_number(self):
        from decimal import Decimal
        # label punctuation and one label are fine
        for good, want in (("EGP. 100", "100"), ("EGP.1000", "1000"), ("100 \u062c.\u0645", "100"),
                           ("SAR 1,234.50", "1234.50"), ("1\u00a0234,50", "1234.50"), ("1.234,50", "1234.50"),
                           ("Total: 100", "100"), ("\u22125", "-5")):
            self.assertEqual(self._num(good), Decimal(want), good)
        # two separate numbers are unreadable, never merged or guessed
        for bad in ("Qty 2 Total 100", "1 \u062c.\u0645 000", "5 - 3", "1 23", "Qty 2 100", "12 3 4", "50 CR", "50 DR", "50 cr.", "CR 50", "(50 CR)", "#12 150", "100 200", "10 100", "12 100 pcs", "EGP 1 234 SAR"):
            self.assertIsNone(self._num(bad), bad)
        # space-grouped thousands read as one number
        for good, want in (("1 000", "1000"), ("1 234,50", "1234.50"), ("12 345,67", "12345.67"), ("1 234 567,89", "1234567.89"),
                           ("EGP 1 234", "1234"), ("1\u202f234", "1234"), ("1\u2009234", "1234"), ("1 234,50 \u0631.\u0633", "1234.50"),
                           ("\u0661 \u0662\u0663\u0664", "1234")):
            self.assertEqual(self._num(good), Decimal(want), good)

    def test_currency_labels_and_normal_amounts_still_read(self):
        from decimal import Decimal
        for good, want in (("EGP 100", "100"), ("100 EGP", "100"), ("1,234.50", "1234.50"), ("LE 75.5", "75.5"), ("(500)", "-500"), ("٣٥٠", "350")):
            self.assertEqual(cc.num(good), Decimal(want), good)


class CiPinned(unittest.TestCase):
    def test_workflow_actions_pinned_to_sha(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            uses = re.findall(r"uses:\s*(\S+)", f.read())
        self.assertTrue(uses)
        for u in uses:
            self.assertRegex(u, r"@[0-9a-f]{40}$")


class ReaderEdges(unittest.TestCase):
    def read(self, text):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "x.csv")
        Path(p).write_text(text, encoding="utf-8")
        return p

    def test_duplicate_column_names_refused(self):
        with self.assertRaises(cc.UserError) as cm:
            cc.read_table(self.read("a,a\n1,2\n"))
        self.assertIn("appears more than once", str(cm.exception))

    def test_one_blank_column_name_ok_two_refused(self):
        h, rows = cc.read_table(self.read("a,\n1,2\n"))
        self.assertEqual(rows[0][""], "2")
        with self.assertRaises(cc.UserError) as cm:
            cc.read_table(self.read(",,x\n1,2,3\n"))
        self.assertIn("no name", str(cm.exception))

    def test_column_named_like_internal_keys_keeps_user_data(self):
        h, rows = cc.read_table(self.read("_row,_name,_norm,_id\nx,y,z,w\n"))
        self.assertEqual([rows[0][k] for k in h], ["x", "y", "z", "w"])
        self.assertEqual(rows[0]["\x00row"], 2)


class MetaBomb(unittest.TestCase):
    def _xlsx(self, workbook_xml):
        d = tempfile.mkdtemp()
        p = d + "/b.xlsx"
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", workbook_xml)
            z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData><row r='1'><c r='A1' t='inlineStr'><is><t>a</t></is></c></row></sheetData></worksheet>")
        return p

    def test_workbook_xml_bomb_refused_not_read(self):
        # cyber: a tiny xlsx whose workbook.xml inflates to hundreds of MB used to be read whole
        p = self._xlsx("<workbook>" + "<!-- -->" * 700000 + "</workbook>")
        self.assertLess(os.path.getsize(p), 100000)
        with self.assertRaises(cc.UserError) as cm:
            cc.read_table(p)
        self.assertIn("larger than", str(cm.exception))

    def test_workbook_xml_doctype_refused(self):
        p = self._xlsx('<!DOCTYPE x [<!ENTITY a "b">]><workbook/>')
        with self.assertRaises(cc.UserError):
            cc.read_table(p)

    def test_unresolved_first_tab_is_an_error_not_a_guess(self):
        p = self._xlsx("<workbook/>")  # a workbook.xml with no tab list: refuse, do not guess
        with self.assertRaises(cc.UserError):
            cc.read_table(p)
        # several sheets and no usable tab list: refuse
        d = tempfile.mkdtemp()
        q = d + "/two.xlsx"
        sh = "<worksheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'><sheetData><row r='1'><c r='A1' t='inlineStr'><is><t>%s</t></is></c></row></sheetData></worksheet>"
        with zipfile.ZipFile(q, "w") as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
            z.writestr("xl/worksheets/sheet1.xml", sh % "one")
            z.writestr("xl/worksheets/sheet2.xml", sh % "two")
        with self.assertRaises(cc.UserError) as cm:
            cc.read_table(q)
        self.assertIn("first tab", str(cm.exception))

    def test_first_tab_follows_workbook_order_and_dangling_rel_errors(self):
        d = tempfile.mkdtemp()
        ns = "xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main' xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'"
        sh = "<worksheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'><sheetData><row r='1'><c r='A1' t='inlineStr'><is><t>%s</t></is></c></row></sheetData></worksheet>"
        def build(path, target):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("xl/workbook.xml", f"<workbook {ns}><sheets><sheet name='First' sheetId='1' r:id='rId9'/></sheets></workbook>")
                z.writestr("xl/_rels/workbook.xml.rels", "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'><Relationship Id='rId9' Target='%s'/></Relationships>" % target)
                z.writestr("xl/worksheets/sheet1.xml", sh % "wrong")
                z.writestr("xl/worksheets/sheet2.xml", sh % "right")
        ok = d + "/ok.xlsx"; build(ok, "worksheets/sheet2.xml")
        h, _ = cc.read_table(ok)
        self.assertEqual(h, ["right"])
        bad = d + "/bad.xlsx"; build(bad, "worksheets/sheet9.xml")
        with self.assertRaises(cc.UserError):
            cc.read_table(bad)


class TextBudget(unittest.TestCase):
    def test_text_budget_refuses_huge_file(self):
        d = tempfile.mkdtemp(); p = d + "/w.csv"
        with open(p, "w", encoding="utf-8") as f:
            f.write("name\n" + "ابجد هوز\n" * 1000)
        keep = cc.MAX_DATA_MB
        cc.MAX_DATA_MB = 0.001
        try:
            with self.assertRaises(cc.UserError):
                cc.read_table(p)
        finally:
            cc.MAX_DATA_MB = keep


if __name__ == "__main__":
    unittest.main()
