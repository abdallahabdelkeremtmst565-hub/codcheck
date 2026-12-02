# COD statement check

Orders read: 69. Statement lines read: 68. Findings: 10.

| finding | rows | money involved |
|---|---|---|
| delivered_not_paid | 1 | 900.00 |
| missing_from_statement | 1 | 700.00 |
| unknown_in_statement | 1 | |
| short_collection | 1 | 150.00 |
| over_collection | 1 | 60.00 |
| fee_above_rate | 1 | 20.00 |
| return_fee_on_delivered | 1 | 22.50 |
| status_conflict | 1 | 1200.00 |
| duplicate_line | 1 | |
| net_mismatch | 1 | 17.00 |

Money involved is the amount that may be owed to you or wrongly charged, per row. It is not added across
findings because one order can appear in more than one. Row numbers count rows that have data (header is row 1); empty rows are skipped, so a number can be lower than the Excel row.
This lists differences only. Check each row with the courier before claiming anything.
