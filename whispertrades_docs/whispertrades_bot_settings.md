# WhisperTrades Community Library - Bot Settings

Scraped from https://whispertrades.com/community/library (authenticated).
Each strategy detail page was opened and its "Backtest Positions" table extracted.

Strategies with detail pages: 30 | With settings rows: 28

Note: 4 library cards had no detail URL (2 Position History/Bot entries, 1 Track Record, 1 report-only).
Report pages (live-trade reports) show performance only, no position settings table.

## 1. WO Modified 1 DTE

URL: https://whispertrades.com/reports/269BJOGROR/view?from=community

_No position settings table on this page (report-only view)._

## 2. WO Modified 1 DTE SMALL

URL: https://whispertrades.com/backtests/CUC1XLPVPQ/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 10x contract |
| Fee | $0.65/contract |
| Slippage (entry) | 70% |
| Slippage (exit) | 70% |
| Frequency | Daily (Monday,Tuesday,Wednesday,Thursday) |
| DTE | 1 DTE (1 min - 1 max) |
| Delta | -0.045 PUT |
| Spread width | Put 25 wide |
| Other filters | Avoid 1 day before to 0 days after FOMC ; Avoid 1 day before to 1 day after CPI ; Avoid 2 days before to 0 days after NFP (Jobs Report), GDP |
| Profit target | 80% |

Raw: `1P Put spread SPXW Put Credit Spread 10x contracts / $0.65 fee per contract 70% slippage at entry 70% slippage at exit / Daily Monday, Tuesday, Wednesday, Thursday After 1:00 PM Before 1:04 PM 1 DTE (1 min - 1 max) -0.045 PUT Δ Put spread 25 wide Avoid 1 day before to 0 days after FOMC Avoid 1 day before to 1 day after CPI Avoid 2 days before to 0 days after NFP (Jobs Report), GDP / 80% profit target`

## 3. Mondays

URL: https://whispertrades.com/backtests/EV3N8QTVD6/view?from=community

### Variant 1: Monday 60t40 SPXW Put Credit Spread 2x contracts

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 2x contract |
| Fee | $1.00/contract |
| Fill model | dynamic |
| Frequency | Weekly (Monday) |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Premium filters | $0.10 target premium; $0.50 starting premium |
| Stop loss | 290% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |
| Trailing | trail 40% after 60% |
| Close short strike only | yes |

Raw: `Monday 60t40 SPXW Put Credit Spread 2x contracts / $1.00 fee per contract Dynamic fill model / Weekly Monday at 9:31 AM 0 DTE (0 min - 0 max) -0.1 PUT Δ (5.0 min - 12.0 max) Put spread $0.10 target premium Put spread 300 max width Over $0.50 starting premium / $0.05 premium -0.4 PUT Δ loss 290% stop loss Aggressive stop sensitivity Trail 40% profit after position hits 60% profit Close short strike only`

### Variant 2: Monday VIX filter SPXW Put Credit Spread 2x contracts

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 2x contract |
| Fee | $1.00/contract |
| Fill model | dynamic |
| Frequency | Weekly (Monday) |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Premium filters | $0.10 target premium; $0.50 starting premium |
| Other filters | Avoid 1 day before to 0 days after FOMC |
| Stop loss | 290% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |
| Close short strike only | yes |

Raw: `Monday VIX filter SPXW Put Credit Spread 2x contracts / $1.00 fee per contract Dynamic fill model / Weekly Monday at 9:31 AM 0 DTE (0 min - 0 max) -0.1 PUT Δ (5.0 min - 12.0 max) Put spread $0.10 target premium Put spread 300 max width Over $0.50 starting premium Under 20.0 VIX Under 20 IV Rank Under -0.20% from open Avoid 1 day before to 0 days after FOMC / $0.05 premium -0.4 PUT Δ loss 290% stop loss Aggressive stop sensitivity Close short strike only`

### Variant 3: Monday SPXW Put Credit Spread 2x contracts

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 2x contract |
| Fee | $1.00/contract |
| Fill model | dynamic |
| Frequency | Weekly (Monday) |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Premium filters | $0.10 target premium; $0.50 starting premium |
| Stop loss | 290% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |
| Close short strike only | yes |

Raw: `Monday SPXW Put Credit Spread 2x contracts / $1.00 fee per contract Dynamic fill model / Weekly Monday at 9:31 AM 0 DTE (0 min - 0 max) -0.1 PUT Δ (5.0 min - 12.0 max) Put spread $0.10 target premium Put spread 300 max width Over $0.50 starting premium / $0.05 premium -0.4 PUT Δ loss 290% stop loss Aggressive stop sensitivity Close short strike only`

## 4. Narrow 0 DTE 1:35 PM Iron Condor - hold to expiration

URL: https://whispertrades.com/backtests/PYADEIGCFA/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Iron Condor |
| Size | 12.00x leverage |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.45 PUT; 0.4 CALL |
| Spread width | Call 5 wide; Put 5 wide |
| Other filters | Under 37.0% IV Underlying 0.20% above 8-day SM; Avoid 0 days before to 0 days after FOMC |

Raw: `Narrow 0 DTE 1:35 PM IC SPXW Short Iron Condor 12.00x leverage / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 1:35 PM Before 1:56 PM 0 DTE (0 min - 0 max) -0.45 PUT Δ / 0.4 CALL Δ Call spread 5 wide Put spread 5 wide Under 23.0 VIX Under 37.0% IV Underlying 0.20% above 8-day SMA Avoid 0 days before to 0 days after FOMC /`

## 5. 0-DTE Call Spread 50D/35w ORB(high) | LSE Updates

URL: https://whispertrades.com/backtests/LPFQWK4I1P/view?from=community

| Setting | Value |
|---|---|
| Position type | Call Debit Spread |
| Size | 1x contract |
| Fee | $1.15/contract |
| Slippage (entry) | 60% |
| Slippage (exit) | 60% |
| Frequency | Daily (Tuesday,Wednesday,Thursday,Friday) |
| DTE | 0 DTE (0 max) |
| Delta | 0.5 CALL |
| Spread width | Call 35 wide |
| Other filters | Under 501,000,000 total GEX; Over 0.01% from today's high before 9:45 ; Underlying 0.01% above 5-day SMA |

Raw: `Bull Call Spread SPXW Call Debit Spread 1x contract / $1.15 fee per contract 60% slippage at entry 60% slippage at exit / Daily Tuesday, Wednesday, Thursday, Friday After 9:45 AM Before 2:00 PM 0 DTE (0 max) 0.5 CALL Δ Call spread 35 wide Under 501,000,000 total GEX Over 0.01% from today's high before 9:45 AM Underlying 0.01% above 5-day SMA /`

## 6. 0-DTE Call Spread 50D/35w ORB(high) with >5 sma

URL: https://whispertrades.com/backtests/DFZGG8W3RF/view?from=community

| Setting | Value |
|---|---|
| Position type | Call Debit Spread |
| Size | 1x contract |
| Fee | $1.15/contract |
| Slippage (entry) | 60% |
| Slippage (exit) | 60% |
| Frequency | Daily |
| DTE | 0 DTE (0 max) |
| Delta | 0.5 CALL |
| Spread width | Call 35 wide |
| Other filters | Over 0.01% from today's high before 9:45 ; Underlying 0.01% above 5-day SMA |

Raw: `Bull Call Spread SPXW Call Debit Spread 1x contract / $1.15 fee per contract 60% slippage at entry 60% slippage at exit / Daily After 9:45 AM Before 2:00 PM 0 DTE (0 max) 0.5 CALL Δ Call spread 35 wide Over 0.01% from today's high before 9:45 AM Underlying 0.01% above 5-day SMA /`

## 7. 0 DTE 3:00 PM 18Δ|60Δ CCS 10Δ|55Δ PCS

URL: https://whispertrades.com/backtests/LDWLQBVXEX/view?from=community

### Variant 1: 3:00 PM 18Δ / 55Δ CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 70% |
| Slippage (exit) | 70% |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.18 CALL |
| Spread width | Call 2.00% from CALL strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `3:00 PM 18Δ / 55Δ CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 70% slippage at entry 70% slippage at exit / Daily After 3:00 PM Before 3:00 PM 0 DTE (0 min - 0 max) 0.18 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 0.6 CALL Δ loss Aggressive stop sensitivity`

### Variant 2: 3:00 PM 10Δ / 55Δ PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 70% |
| Slippage (exit) | 70% |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Spread width | Put 2.00% from PUT strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `3:00 PM 10Δ / 55Δ PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 70% slippage at entry 70% slippage at exit / Daily After 3:00 PM Before 3:00 PM 0 DTE (0 min - 0 max) -0.1 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium -0.55 PUT Δ loss Aggressive stop sensitivity`

## 8. Dadley Flytrap (SIB.D0) 0 DTE Short Iron Butterfly

URL: https://whispertrades.com/backtests/02SBLZEIK7/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Iron Butterfly |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.51 CALL |
| Spread width | Call 2.00% from CALL strike; Put 2.00% from PUT strike |
| Premium stop | $0.10 |
| Trailing | trail 55% |

Raw: `T41.0DYC.SIB.D0 51C/2% 12:03 SPXW Short Iron Butterfly 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 12:03 PM Before 12:40 PM 0 DTE (0 min - 0 max) 0.51 CALL Δ Call spread 2.00% from CALL strike Put spread 2.00% from PUT strike Between 14.0 and 35.0 VIX Under 30 IV Rank Between -2.00% and 2.00% from open / $0.10 premium Trail 55% profit Aggressive trailing stop sensitivity`

## 9. 0 DTE 35Δ 11:00 AM ORB PCS comparison

URL: https://whispertrades.com/backtests/M1QCHUDEDL/view?from=community

### Variant 1: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 0 DTE 30/60Δ ORB PCS 50t40 200 SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.3 PUT Δ Put spread $0.05 target premium Put spread 300 max width Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium -0.6 PUT Δ loss 200% stop loss Super Aggressive stop sensitivity Trail 40% profit after position hits 50% profit`

### Variant 2: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 0 DTE 35/60Δ ORB PCS 50t40 200 SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.35 PUT Δ Put spread $0.05 target premium Put spread 300 max width Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium -0.6 PUT Δ loss 200% stop loss Super Aggressive stop sensitivity Trail 40% profit after position hits 50% profit`

### Variant 3: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 0 DTE 35Δ ORB PCS [orig] SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.35 PUT Δ Put spread 3.00% from PUT strike Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium 150% stop loss Super Aggressive stop sensitivity`

### Variant 4: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 0 DTE 50/80Δ ORB PCS 50t40 200 SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.5 PUT Δ Put spread $0.05 target premium Put spread 300 max width Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium -0.8 PUT Δ loss 200% stop loss Super Aggressive stop sensitivity Trail 40% profit after position hits 50% profit`

### Variant 5: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 0 DTE 50/80Δ ORB PCS 50t40 150 SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.5 PUT Δ Put spread $0.05 target premium Put spread 300 max width Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium -0.8 PUT Δ loss 150% stop loss Super Aggressive stop sensitivity Trail 40% profit after position hits 50% profit`

## 10. -0.2 from open 25/60 200SL vs trailing

URL: https://whispertrades.com/backtests/FASHHZG96A/view?from=community

### Variant 1: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 25/60 50t40 200sl 50t40 SPXW Call Credit Spread 1x contract / $1.00 fee per contract 60% slippage at entry 75% slippage at exit / Daily After 9:32 AM Before 11:00 AM 0 DTE (0 min - 0 max) 0.25 CALL Δ Call spread $0.10 target premium Call spread 300 max width Under -0.20% from open / $0.05 premium 0.6 CALL Δ loss 200% stop loss Trail 40% profit after position hits 50% profit Close short strike only`

### Variant 2: (unnamed)

| Setting | Value |
|---|---|

Raw: `/ 25/60 50t40 200sl SPXW Call Credit Spread 1x contract / $1.00 fee per contract 60% slippage at entry 75% slippage at exit / Daily After 9:32 AM Before 11:00 AM 0 DTE (0 min - 0 max) 0.25 CALL Δ Call spread $0.10 target premium Call spread 300 max width Under -0.20% from open / $0.05 premium 0.6 CALL Δ loss 200% stop loss Close short strike only`

## 11. 0 DTE 35Δ 11:00 AM ORB PCS

URL: https://whispertrades.com/backtests/3DZBBG9NBG/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 75% |
| Slippage (exit) | 75% |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.35 PUT |
| Spread width | Put 3.00% from PUT strike |
| Other filters | Over 0.01% from today's high between 9:31 ; Underlying 0.01% above 8-day SMA; Avoid 0 days before to 0 days after FOMC |
| Stop loss | 150% |
| Premium stop | $0.05 |
| Stop sensitivity | Super Aggressive |

Raw: `0 DTE 50Δ ORB PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close 75% slippage at entry 75% slippage at exit / Daily After 11:01 AM Before 3:00 PM 0 DTE (0 min - 0 max) -0.35 PUT Δ Put spread 3.00% from PUT strike Over 0.01% from today's high between 9:31 AM and 11:00 AM Underlying 0.01% above 8-day SMA Avoid 0 days before to 0 days after FOMC / $0.05 premium 150% stop loss Super Aggressive stop sensitivity`

## 12. 4DTE 15D PCS 60tp 200SL

URL: https://whispertrades.com/backtests/F93V3R5NKK/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Slippage (entry) | 60% |
| Slippage (exit) | 75% |
| Frequency | Weekly (Monday) |
| DTE | 4 DTE (3 min - 4 max) |
| Delta | -0.15 PUT |
| Premium filters | $0.05 target premium |
| Profit target | 60% |
| Stop loss | 200% |
| Premium stop | $0.05 |
| Trailing | trail 50% after 60% |
| Close short strike only | yes |

Raw: `4DTE 15D PCS 60tp 200SL SPXW Put Credit Spread 1x contract / $1.00 fee per contract 60% slippage at entry 75% slippage at exit / Weekly Monday at 9:31 AM 4 DTE (3 min - 4 max) -0.15 PUT Δ Put spread $0.05 target premium Put spread 600 max width / 60% profit target $0.05 premium 200% stop loss Trail 50% profit after position hits 60% profit Close short strike only`

## 13. $25/$5 1DTE PCS 55D SL close short only

URL: https://whispertrades.com/backtests/54D34UV9BV/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Slippage (entry) | 60% |
| Slippage (exit) | 75% |
| Frequency | Daily |
| DTE | 1 DTE (1 min - 1 max) |
| Premium filters | $0.05 target premium |
| Close short strike only | yes |

Raw: `$25/$5 SPXW Put Credit Spread 1x contract / $1.00 fee per contract 60% slippage at entry 75% slippage at exit / Daily After 3:55 PM Before 3:58 PM 1 DTE (1 min - 1 max) PUT $0.25 premium Put spread $0.05 target premium Put spread 300 max width / -0.55 PUT Δ loss Close short strike only`

## 14. 1550 20∆ SP 14D 30%pt/50∆sl ↑

URL: https://whispertrades.com/backtests/ZUQSEEHDU9/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Put |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $0.82/contract |
| Slippage (entry) | 60% |
| Slippage (exit) | 80% |
| Frequency | Daily |
| Delta | -0.2 PUT |
| Profit target | 30% |

Raw: `1550 20∆ SP 14D 30%pt/50∆sl ↑ SPXW Short Put 1x contract 20.0% notional withheld / $0.82 fee per contract 60% slippage at entry 80% slippage at exit / Daily After 3:50 PM 14 DTE -0.2 PUT Δ / 30% profit target -0.5 PUT Δ loss`

## 15. Buckeye|PCS|7DTE |4D/1.4%w,Fri-1:58, 1900% | >-1%FC

URL: https://whispertrades.com/backtests/7UNHVFLGOZ/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Frequency | Weekly (Friday) |
| DTE | 7 DTE (5 min - 8 max) |
| Delta | -0.04 PUT |
| Spread width | Put 1.40% from PUT strike |
| Stop loss | 1900% |

Raw: `SPXW Put Credit Spread #1 SPXW Put Credit Spread 1x contract / $1.00 fee per contract 80% slippage at entry 80% slippage at exit / Weekly Friday at 1:58 PM 7 DTE (5 min - 8 max) -0.04 PUT Δ Put spread 1.40% from PUT strike Over -1.00% from close / 1900% stop loss`

## 16. CallDebit_10:00_50d_5w_up0.3%_exWe

URL: https://whispertrades.com/backtests/KJC8QWFOQY/view?from=community

| Setting | Value |
|---|---|
| Position type | Call Debit Spread |
| Size | 1x contract |
| Fee | $0.80/contract |
| Assignment/exercise fee | $5.00 |
| Slippage (entry) | 60% |
| Slippage (exit) | 60% |
| Frequency | Daily (Monday,Tuesday,Thursday,Friday) |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.5 CALL |
| Spread width | Call 5 wide |
| Other filters | Over 0.30% from open |

Raw: `0.3% Min %Open SPXW Call Debit Spread 1x contract / $0.80 fee per contract $5.00 assignment/exercise fee 60% slippage at entry 60% slippage at exit / Daily Monday, Tuesday, Thursday, Friday After 10:00 AM 0 DTE (0 min - 0 max) 0.5 CALL Δ Call spread 5 wide Over 0.30% from open /`

## 17. PCS, 7DTE, 4D/1.4%Wide, Fri-1:58, 1900% SL

URL: https://whispertrades.com/backtests/GDLRKQDOUU/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Frequency | Weekly (Friday) |
| DTE | 7 DTE (5 min - 8 max) |
| Delta | -0.04 PUT |
| Spread width | Put 1.40% from PUT strike |
| Stop loss | 1900% |

Raw: `SPXW Put Credit Spread #1 SPXW Put Credit Spread 1x contract / $1.00 fee per contract 80% slippage at entry 80% slippage at exit / Weekly Friday at 1:58 PM 7 DTE (5 min - 8 max) -0.04 PUT Δ Put spread 1.40% from PUT strike / 1900% stop loss`

## 18. July 1 2026 till Aug 16th

URL: https://whispertrades.com/reports/JYNYTPLCPE/view?from=community

_No position settings table on this page (report-only view)._

## 19. 1 DTE ATM PDS in weakening markets

URL: https://whispertrades.com/backtests/P9M6O2DXO4/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Debit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 70% |
| Slippage (exit) | 70% |
| Frequency | Daily |
| DTE | 1 DTE (1 min - 1 max) |
| Delta | -0.5 PUT |
| Other filters | Under 30.0% IV Under 0.50% from close Underlying 0.20% below 21-day SM |

Raw: `SPXW Put Debit Spread #1 SPXW Put Debit Spread 1x contract / $1.00 fee per contract $0.05 free to close 70% slippage at entry 70% slippage at exit / Daily After 9:33 AM 1 DTE (1 min - 1 max) -0.5 PUT Δ Put spread -0.15 Δ Under 30.0% IV Under 0.50% from close Underlying 0.20% below 21-day SMA /`

## 20. SPX_PutCredit_1_DTE_14:05_3d_25w_TPno_exTh_IVR<50

URL: https://whispertrades.com/backtests/OGVTIMGYBJ/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $0.80/contract |
| Assignment/exercise fee | $5.00 |
| Slippage (entry) | 60% |
| Slippage (exit) | 60% |
| Frequency | Daily (Monday,Tuesday,Wednesday,Friday) |
| DTE | 1 DTE (1 min - 3 max) |
| Delta | -0.03 PUT |
| Spread width | Put 25 wide |
| Other filters | Avoid 1 day before to 1 day after FOMC |

Raw: `SPXW Put Credit Spread #1 SPXW Put Credit Spread 1x contract / $0.80 fee per contract $5.00 assignment/exercise fee 60% slippage at entry 60% slippage at exit / Daily Monday, Tuesday, Wednesday, Friday After 2:05 PM 1 DTE (1 min - 3 max) -0.03 PUT Δ Put spread 25 wide Under 50 IV Rank Avoid 1 day before to 1 day after FOMC /`

## 21. SPX_PutCredit_15:40_20d_15w_TPnoSL300

URL: https://whispertrades.com/backtests/YHT91UG8HG/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $0.80/contract |
| Assignment/exercise fee | $5.00 |
| Slippage (entry) | 60% |
| Slippage (exit) | 60% |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.2 PUT |
| Spread width | Put 15 wide |
| Other filters | Avoid 0 days before to 0 days after FOMC |
| Stop loss | 300% |
| Stop sensitivity | Aggressive |

Raw: `SPXW Put Credit Spread #1 SPXW Put Credit Spread 1x contract / $0.80 fee per contract $5.00 assignment/exercise fee 60% slippage at entry 60% slippage at exit / Daily After 3:40 PM Before 3:55 PM 0 DTE (0 min - 0 max) -0.2 PUT Δ Put spread 15 wide Avoid 0 days before to 0 days after FOMC / 300% stop loss Aggressive stop sensitivity`

## 22. 11:30 0DTE Call 2.2D/1800%, >10 SMA, No IV

URL: https://whispertrades.com/backtests/LYVMELTVXW/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Call |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Cooldown | 1 min |
| Frequency | Sequential |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.022 CALL |
| Other filters | Underlying 0.01% above 10-day SMA |
| Stop loss | 1800% |

Raw: `SPXW Short Call #1 SPXW Short Call 1x contract 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades 80% slippage at entry 80% slippage at exit / Sequential (1 max entries per day) After 11:30 AM Before 3:15 PM 0 DTE (0 min - 0 max) 0.022 CALL Δ Underlying 0.01% above 10-day SMA / 1800% stop loss`

## 23. 12:20 0DTE Call 2.2D/1800%, >10 SMA, No IV

URL: https://whispertrades.com/backtests/LNYG3YT70Q/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Call |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Cooldown | 1 min |
| Frequency | Sequential |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.022 CALL |
| Other filters | Underlying 0.01% above 10-day SMA |
| Stop loss | 1800% |

Raw: `SPXW Short Call #1 SPXW Short Call 1x contract 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades 80% slippage at entry 80% slippage at exit / Sequential (1 max entries per day) After 12:20 PM Before 3:15 PM 0 DTE (0 min - 0 max) 0.022 CALL Δ Underlying 0.01% above 10-day SMA / 1800% stop loss`

## 24. 1DTE, 1:59 2.4D PCS, 4.5% Wide, 1000%SL

URL: https://whispertrades.com/backtests/91FAX084XU/view?from=community

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Frequency | Daily |
| DTE | 1 DTE (1 min - 4 max) |
| Delta | -0.024 PUT |
| Spread width | Put 4.50% from PUT strike |
| Stop loss | 1000% |
| Stop sensitivity | Aggressive |

Raw: `SPXW Put Credit Spread #1 SPXW Put Credit Spread 1x contract / $1.00 fee per contract 80% slippage at entry 80% slippage at exit / Daily After 1:59 PM 1 DTE (1 min - 4 max) -0.024 PUT Δ Put spread 4.50% from PUT strike / 1000% stop loss Aggressive stop sensitivity`

## 25. 1DTE, 1:59 2.4D Put, 1000%SL

URL: https://whispertrades.com/backtests/QU0HOV7BTA/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Put |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Frequency | Daily |
| DTE | 1 DTE (1 min - 4 max) |
| Delta | -0.024 PUT |
| Stop loss | 1000% |
| Stop sensitivity | Aggressive |

Raw: `SPXW Short Put #1 SPXW Short Put 1x contract 20.0% notional withheld / $1.00 fee per contract 80% slippage at entry 80% slippage at exit / Daily After 1:59 PM 1 DTE (1 min - 4 max) -0.024 PUT Δ / 1000% stop loss Aggressive stop sensitivity`

## 26. 2:30 0DTE Put 2.2D/2000%, No SMA, No IV

URL: https://whispertrades.com/backtests/U7YKFCBFIU/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Put |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Cooldown | 1 min |
| Frequency | Sequential |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.022 PUT |
| Stop loss | 2000% |

Raw: `SPXW Short Put #1 SPXW Short Put 1x contract 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades 80% slippage at entry 80% slippage at exit / Sequential (1 max entries per day) After 2:30 PM Before 3:15 PM 0 DTE (0 min - 0 max) -0.022 PUT Δ / 2000% stop loss`

## 27. 1:30 0DTE Put 2.2D/1400%, No SMA, No IV

URL: https://whispertrades.com/backtests/MP2XB3LEER/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Put |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Cooldown | 1 min |
| Frequency | Sequential |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.022 PUT |
| Stop loss | 1400% |

Raw: `SPXW Short Put #1 SPXW Short Put 1x contract 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades 80% slippage at entry 80% slippage at exit / Sequential (1 max entries per day) After 1:30 PM Before 3:15 PM 0 DTE (0 min - 0 max) -0.022 PUT Δ / 1400% stop loss`

## 28. 1:30 0DTE Call 2.2D/1400%, >10 SMA, No IV

URL: https://whispertrades.com/backtests/OOMT8Z28SR/view?from=community

| Setting | Value |
|---|---|
| Position type | Short Call |
| Size | 1x contract |
| Notional | 20.0% withheld |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Slippage (entry) | 80% |
| Slippage (exit) | 80% |
| Cooldown | 1 min |
| Frequency | Sequential |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.022 CALL |
| Other filters | Underlying 0.01% above 10-day SMA |
| Stop loss | 1400% |

Raw: `SPXW Short Call #1 SPXW Short Call 1x contract 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades 80% slippage at entry 80% slippage at exit / Sequential (1 max entries per day) After 1:30 PM Before 3:15 PM 0 DTE (0 min - 0 max) 0.022 CALL Δ Underlying 0.01% above 10-day SMA / 1400% stop loss`

## 29. WealthyOption

URL: https://whispertrades.com/backtests/RQYM0YUDDQ/view?from=community

### Variant 1: 6.5D put 72% PT SPXW Short Put 80.0% portfolio 20.0% notional withheld

| Setting | Value |
|---|---|
| Position type | Short Put |
| Notional | 20.0% withheld |
| Portfolio | 80.0% portfolio |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Cooldown | 1 min |
| Fill model | dynamic |
| Frequency | Sequential |
| DTE | 1 DTE (1 min - 4 max) |
| Delta | -0.065 PUT |
| Profit target | 72% |

Raw: `6.5D put 72% PT SPXW Short Put 80.0% portfolio 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades Dynamic fill model / Sequential After 9:34 AM 1 DTE (1 min - 4 max) -0.065 PUT Δ Double 0 DTE at 3:50 PM / 72% profit target`

### Variant 2: 2.5D call 80% PT SPXW Short Call 80.0% portfolio 20.0% notional withheld

| Setting | Value |
|---|---|
| Position type | Short Call |
| Notional | 20.0% withheld |
| Portfolio | 80.0% portfolio |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Cooldown | 1 min |
| Fill model | dynamic |
| Frequency | Sequential |
| DTE | 1 DTE (1 min - 4 max) |
| Delta | 0.025 CALL |
| Profit target | 80% |

Raw: `2.5D call 80% PT SPXW Short Call 80.0% portfolio 20.0% notional withheld / $1.00 fee per contract $0.05 free to close 1 minute between trades Dynamic fill model / Sequential Before 3:00 PM 1 DTE (1 min - 4 max) 0.025 CALL Δ / 80% profit target`

## 30. Whispertrades Benchmarks

URL: https://whispertrades.com/backtests/QBPCTJIVF0/view?from=community

### Variant 1: 9:31 AM 12Δ / 350% CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.12 CALL |
| Spread width | Call 2.00% from CALL strike |
| Stop loss | 350% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `9:31 AM 12Δ / 350% CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 9:31 AM Before 9:31 AM 0 DTE (0 min - 0 max) 0.12 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 350% stop loss Aggressive stop sensitivity`

### Variant 2: 9:31 AM 10Δ / 125% PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Spread width | Put 2.00% from PUT strike |
| Stop loss | 125% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `9:31 AM 10Δ / 125% PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 9:31 AM Before 9:31 AM 0 DTE (0 min - 0 max) -0.1 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium 125% stop loss Aggressive stop sensitivity`

### Variant 3: 11:00 AM 8Δ / 35Δ CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.08 CALL |
| Spread width | Call 2.00% from CALL strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `11:00 AM 8Δ / 35Δ CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 11:00 AM Before 11:00 AM 0 DTE (0 min - 0 max) 0.08 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 0.35 CALL Δ loss Aggressive stop sensitivity`

### Variant 4: 11:00 AM 18Δ / 65Δ PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.18 PUT |
| Spread width | Put 2.00% from PUT strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `11:00 AM 18Δ / 65Δ PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 11:00 AM Before 11:00 AM 0 DTE (0 min - 0 max) -0.18 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium -0.65 PUT Δ loss Aggressive stop sensitivity`

### Variant 5: 12:00 PM 10Δ / 50Δ CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.1 CALL |
| Spread width | Call 2.00% from CALL strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `12:00 PM 10Δ / 50Δ CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 12:00 PM Before 12:00 PM 0 DTE (0 min - 0 max) 0.1 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 0.5 CALL Δ loss Aggressive stop sensitivity`

### Variant 6: 12:00 PM 10Δ / 60Δ PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Spread width | Put 2.00% from PUT strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `12:00 PM 10Δ / 60Δ PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 12:00 PM Before 12:00 PM 0 DTE (0 min - 0 max) -0.1 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium -0.6 PUT Δ loss Aggressive stop sensitivity`

### Variant 7: 1:00 PM 30Δ / 100% CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.3 CALL |
| Spread width | Call 2.00% from CALL strike |
| Stop loss | 100% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `1:00 PM 30Δ / 100% CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 1:00 PM Before 1:00 PM 0 DTE (0 min - 0 max) 0.3 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 100% stop loss Aggressive stop sensitivity`

### Variant 8: 1:00 PM 15Δ / 300% PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.15 PUT |
| Spread width | Put 2.00% from PUT strike |
| Stop loss | 300% |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `1:00 PM 15Δ / 300% PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 1:00 PM Before 1:00 PM 0 DTE (0 min - 0 max) -0.15 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium 300% stop loss Aggressive stop sensitivity`

### Variant 9: 2:00 PM 8Δ / 50Δ CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.08 CALL |
| Spread width | Call 2.00% from CALL strike |
| Other filters | Avoid 0 days before to 0 days after FOMC |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `2:00 PM 8Δ / 50Δ CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 2:00 PM Before 2:00 PM 0 DTE (0 min - 0 max) 0.08 CALL Δ Call spread 2.00% from CALL strike Avoid 0 days before to 0 days after FOMC / $0.05 premium 0.5 CALL Δ loss Aggressive stop sensitivity`

### Variant 10: 2:00 PM 12Δ / 40Δ PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.12 PUT |
| Spread width | Put 2.00% from PUT strike |
| Other filters | Avoid 0 days before to 0 days after FOMC |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `2:00 PM 12Δ / 40Δ PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 2:00 PM Before 2:00 PM 0 DTE (0 min - 0 max) -0.12 PUT Δ Put spread 2.00% from PUT strike Avoid 0 days before to 0 days after FOMC / $0.05 premium -0.4 PUT Δ loss Aggressive stop sensitivity`

### Variant 11: 3:00 PM 8Δ / 55Δ CCS SPXW Call Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Call Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | 0.08 CALL |
| Spread width | Call 2.00% from CALL strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `3:00 PM 8Δ / 55Δ CCS SPXW Call Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 3:00 PM Before 3:00 PM 0 DTE (0 min - 0 max) 0.08 CALL Δ Call spread 2.00% from CALL strike / $0.05 premium 0.55 CALL Δ loss Aggressive stop sensitivity`

### Variant 12: 3:00 PM 10Δ / 55Δ PCS SPXW Put Credit Spread 1x contract

| Setting | Value |
|---|---|
| Position type | Put Credit Spread |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.1 PUT |
| Spread width | Put 2.00% from PUT strike |
| Premium stop | $0.05 |
| Stop sensitivity | Aggressive |

Raw: `3:00 PM 10Δ / 55Δ PCS SPXW Put Credit Spread 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 3:00 PM Before 3:00 PM 0 DTE (0 min - 0 max) -0.1 PUT Δ Put spread 2.00% from PUT strike / $0.05 premium -0.55 PUT Δ loss Aggressive stop sensitivity`

### Variant 13: 1:30 PM 15Δ / 150% IC SPXW Short Iron Condor 1x contract

| Setting | Value |
|---|---|
| Position type | Short Iron Condor |
| Size | 1x contract |
| Fee | $1.00/contract |
| Free to close | $0.05 |
| Fill model | dynamic |
| Frequency | Daily |
| DTE | 0 DTE (0 min - 0 max) |
| Delta | -0.15 PUT; 0.15 CALL |
| Spread width | Call 2.00% from CALL strike; Put 2.00% from PUT strike |
| Stop loss | 150% |
| Premium stop | $0.10 |
| Stop sensitivity | Aggressive |

Raw: `1:30 PM 15Δ / 150% IC SPXW Short Iron Condor 1x contract / $1.00 fee per contract $0.05 free to close Dynamic fill model / Daily After 1:30 PM Before 1:30 PM 0 DTE (0 min - 0 max) -0.15 PUT Δ / 0.15 CALL Δ Call spread 2.00% from CALL strike Put spread 2.00% from PUT strike / $0.10 premium 150% stop loss Aggressive stop sensitivity`
