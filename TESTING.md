# Verification

Environment: Linux, Python 3.12.16, SQLite (Python standard library).

## Actual results

- 48/48 named unit/integration tests passed.
- 50 seeded random tiny scheduling models were compared to a separate exhaustive enumeration oracle as part of the test suite; match in every case.
- A deterministic fixture requires search beyond the greedy seed; branch-and-bound found all five open seats in 10 nodes.
- A one-node budget on the same fixture returns a feasible partial solution and explicitly reports that the optimum is not proven.
- Demo CLI: 5 staff, 13 availability windows, 7 shifts requiring 11 assignments. Manual assignment + dry-run + saved plan produced 11/11, zero violations; both weeks of the overnight shift were counted. A second plan made no changes.
- Export from an actual fresh database matched the checked-in demo CSV byte-for-byte.
- All sample identifiers and names are synthetic.
- No physical Android/Termux test, browser UI, production database, employment-law compliance, or performance benchmark for arbitrary large datasets is claimed.

Commands:

```bash
python -m unittest discover -s tests -v
python demo/run_demo.py
python tools/build_release.py
```
