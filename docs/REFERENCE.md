# codcheck: reference

```
python3 codcheck.py recon --orders O --statement S --map MAP.json [--rates RATES.json] --out DIR [--raw]
```

Standard library only. Writes `DIR/findings.csv` and `DIR/summary.md`.

## Map file

```
{"orders":    {"id": "...", "total": "...", "status": "...", "zone": "..."},
 "statement": {"ref": "...", "collected": "...", "status": "...", "shipping_fee": "...", "cod_fee": "...", "net": "..."},
 "store_delivered_statuses": [...], "sent_statuses": [...],
 "delivered_statuses": [...], "returned_statuses": [...], "cancelled_statuses": [...],
 "tolerance": "0.01"}
```

Required: `orders.id`, `orders.total`, `statement.ref`, `statement.collected`. Optional keys switch checks on: `status` (both sides) enables status checks, `zone` plus a rates file enables fee checks, `shipping_fee`, `cod_fee` and `net` enable the net check. Status lists are matched in lower case. Cancelled store orders are ignored.

## Extra findings

- `cancelled_but_collected`: the order is cancelled in the store but the courier collected money for it.
- `duplicate_order`: the same id appears twice in the orders file (the second row is not checked).
- `missing_reference`: an order or statement line with an empty id; it cannot be matched.
- `unreadable_amount`: a collected amount, shipping fee or COD fee that is not a number.
- Amounts in brackets, such as `(500)`, and a Unicode minus are read as negative. References keep their letters: `1001.0` matches `1001`, `BW1001.0` matches `bw1001`, and `AB12` never matches `ZX12`. Different spellings of one key inside one file are flagged `ambiguous_ref`.
- A zone missing from the rate card is listed as a note in `summary.md`.

## Rate file

`{"shipping_fee_by_zone": {"Cairo": 35, "Giza": 35}}`. Zone names are matched in lower case against the orders' zone column. Fees must be finite numbers of zero or more. A zone not in the file is not checked and is listed in the summary notes.

## Findings

See the table in the README. `money_at_stake` is the amount for that row: the order amount for missing or conflicting shipments, the difference for short or over collection, the excess for a fee above rate, the return fee, the net difference.

## Safety

- Size limits: 50 MB file, 100 MB per unzipped xlsx part (counted on real bytes), 200,000 rows, 3,000,000 cells, 200 MB of cell text, 1,000 columns. XML with a DOCTYPE or entity declaration is refused. Files are streamed.
- Output cells that start with `=`, `+`, `-` or `@` (not plain numbers) get an apostrophe so a spreadsheet does not run them. `--raw` turns this off.
- Untrusted values in messages and details are cut to 200 characters.
- Inputs: CSV (UTF-8, UTF-16 with BOM, Windows-1256; comma, semicolon or tab) and xlsx (first tab in workbook order). The output folder must not contain the input files, and symlinks/hard links on output paths are refused.

## Tests

`python3 -W error -m unittest discover -s tests` (47 tests). A test regenerates `examples/output/` and the README numbers, so they cannot drift.
