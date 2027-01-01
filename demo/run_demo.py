#!/usr/bin/env python3
"""End-to-end runnable synthetic roster demo; no persistent side effects."""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
DEMO=ROOT/'demo'


def main():
    with tempfile.TemporaryDirectory(prefix='shiftgrid-demo-') as tmp:
        db=Path(tmp)/'demo.sqlite3'
        out=Path(tmp)/'roster.csv'
        prefix=[sys.executable,str(ROOT/'shiftgrid.py'),'--db',str(db)]
        for cmd in [
            ['init'],
            ['load','--staff',str(DEMO/'staff.csv'),'--availability',str(DEMO/'availability.csv'),'--shifts',str(DEMO/'shifts.csv')],
            ['assign','S01','B02'],['plan','--dry-run'],['plan'],
            ['validate'],['status'],['export',str(out)],['plan']]:
            subprocess.run(prefix+cmd,check=True)
        if out.read_bytes()!=(DEMO/'roster.csv').read_bytes():
            raise SystemExit('Demo roster changed unexpectedly.')
        print('DEMO VERIFIED: exported CSV matches the checked-in results byte-for-byte.')


if __name__=='__main__':
    main()
