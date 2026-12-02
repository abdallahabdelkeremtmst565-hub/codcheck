# codcheck

Check the cash-on-delivery statement your courier sends you against your own orders, and see where you are owed money. Free, offline, no install beyond Python. It never logs in anywhere and never sends your customers' data to anyone: you give it files you exported yourself.

## Who it is for

An online shop that ships cash-on-delivery in Egypt or the Gulf. Every settlement the courier transfers money and sends a statement, and the shop has to confirm that each delivered order was paid, at the right amount, with the agreed fees. Doing it by eye in Excel is slow, so mistakes in the courier's favour go unnoticed. Public guides list the same errors again and again (see Evidence).

`codcheck` lists, per shipment, what does not match:

| finding | what it means |
|---|---|
| delivered_not_paid | your store says delivered, the statement has no line |
| missing_from_statement | your store says sent, no line (may still be in transit) |
| unknown_in_statement | a shipment on the statement that is not in your orders |
| short_collection / over_collection | the courier collected less or more than the order amount |
| fee_above_rate | the shipping fee is higher than your contract rate for that zone (needs a rate file) |
| return_fee_on_delivered | a return fee on an order your store shows as delivered |
| status_conflict | store says delivered, courier says returned, or the reverse |
| duplicate_line | two statement lines for one shipment |
| net_mismatch | collected minus fees does not equal the net transfer on the statement |

Each row shows the amount involved. It does not decide who is right. Check each row with the courier before you claim anything. It is not accounting or legal advice.

## Try it in one minute

You need Python 3.9 or newer. In this folder:

```
python3 codcheck.py recon --orders sample/orders.csv --statement sample/courier_statement.csv --map examples/map.json --rates examples/rates.json --out out
```

The sample is invented: 69 orders and 68 statement lines, and the check lists 10 rows. The finished result is in `examples/output/` (open `findings.csv` and `summary.md`).

| ref | finding | detail | money |
|---|---|---|---|
| BW5101 | delivered_not_paid | store says delivered, no line in the courier statement | 900.00 |
| BW5103 | short_collection | to collect 1000.00, courier collected 850.00 | 150.00 |
| BW5104 | fee_above_rate | zone "delta": fee 70.00, contract rate 50 | 20.00 |
| BW5105 | return_fee_on_delivered | return fee 22.50 on an order the store shows as delivered | 22.50 |
| BW5107 | net_mismatch | collected 800.00 - fees 43.00 = 757.00, statement net 740.00 | 17.00 |

## Use it on your own files

1. Export your orders (with the waybill or order number, the amount to collect, the status, the city) and the courier statement (CSV or Excel).
2. Copy `examples/map.json` and write your files' column names in it. Couriers and stores name columns differently, so this step is required. The tool stops with a clear message if a column is not found.
3. Optional: copy `examples/rates.json` and write your contract shipping fee per zone, to get the fee check.
4. Run the command with your files. Read `findings.csv`.

Shipments are matched on the waybill/order number with Arabic digits normalised and letters kept, so `BW0012` matches `BW12` but never `ZX12` or a bare `12`. Two different spellings of one key inside one file are flagged `ambiguous_ref`. A statement with no mapped `cod_fee` column makes the net check assume 0 and the summary says so.

## Evidence this is a real problem

Public guides describing the same checks: wesell.world/guides/shipping-settlement-reconciliation/ (2026-10-07), fawzyismail.com/ar/blog/courier-statement-reconciliation/ (2026-10-24), help.ordexs.com/ar/orders-reconciliation, kun-online.com/blog/cod-shipping-returns-reconciliation. There is also a free web checker at fawzyismail.com/ar/tools/courier-statement-checker/. This repo is the offline, open version with a rate-card check.

## Be careful with

- When a reference lands on one key from different spellings, or an order has several statement lines, the row is flagged and its amounts are NOT calculated against a guessed first line. A blank amount is unknown, never 0. The net check needs the `cod_fee` column mapped and is skipped without it. A formula with no saved result (file never calculated in Excel) gives a warning in the summary.
- The first sheet of an .xlsx is found through the workbook's own tab list. If that cannot be resolved the file is refused, never guessed.
- Built and tested on invented data only. Real courier statements differ: check the first result by hand on a few rows.
- Amounts are compared as given. No VAT, no partial deliveries, no multi-parcel orders.
- The money column is per row and is not summed across findings, because one order can appear under more than one finding.

Details, size limits and safety notes: `docs/REFERENCE.md`. License: MIT.
