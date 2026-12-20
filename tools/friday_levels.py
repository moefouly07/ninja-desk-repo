"""Rebuild the desk levels as they stood before the open on Fri 2026-12-18.

levels_state.json in the repo was updated after Friday's close for 7 symbols
(Monday levels). For a fair replay those 7 take the Auditor's Thursday-night
proposal (auditor-dec18-night.md, section 3); the other 23 are untouched.
"""
import json, sys
src, dst = sys.argv[1], sys.argv[2]
fri = {
    "SPY": (711.43, [711.43, 706.79, 702.75, 695.45, 686.75, 673.61], [719.24, 725.29, 727.64]),
    "QQQ": (657.43, [657.43, 647.05, 641.28, 636.72, 626.34, 607.74], [667.68, 669.61, 671.01, 676.49]),
    "ANT": (134.57, [134.57, 131.84, 131.18, 128.27, 125.36, 117.25, 114.55], [139.89, 140.00]),
    "MU": (811.11, [811.11, 806.34, 777.70, 774.80, 698.21, 666.88], [877.00]),
    "NVDA": (134.39, [134.39, 132.89, 126.54, 124.50, 120.00], [138.46, 141.17]),
    "AMD": (460.44, [460.44, 451.00, 440.50, 429.73, 402.10], [509.38, 512.12]),
    "MSFT": (435.70, [435.70, 426.30, 420.00, 411.30], [441.96, 446.13, 463.36, 477.39]),
}
d = json.load(open(src))
for sym, (piv, sup, res) in fri.items():
    s = d["symbols"][sym]
    s.update(pivot=piv, support=sup, resistance=res, close_date="2026-12-17")
d["updated"] = "replay: Friday 2026-12-18 pre-open levels (7 symbols from auditor-dec18-night.md)"
json.dump(d, open(dst, "w"), ensure_ascii=False, indent=1)
print("written", dst)
