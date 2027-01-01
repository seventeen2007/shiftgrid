#!/usr/bin/env python3
"""Build a deterministic source archive from an explicit allowlist."""
from pathlib import Path
import zipfile
import hashlib

ROOT=Path(__file__).resolve().parent.parent
FILES=[
    '.github/workflows/test.yml','.gitignore','LICENSE','README.md','TESTING.md',
    'shiftgrid.py','demo/availability.csv','demo/staff.csv','demo/shifts.csv',
    'demo/roster.csv','demo/run_demo.py','tests/test_shiftgrid.py','tools/build_release.py'
]
dist=ROOT/'dist';dist.mkdir(exist_ok=True)
dst=dist/'ShiftGrid-v1.0.0.zip'
with zipfile.ZipFile(dst,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
    for file in sorted(FILES):
        info=zipfile.ZipInfo('shiftgrid/'+file,date_time=(2027,1,1,0,0,0))
        info.compress_type=zipfile.ZIP_DEFLATED
        info.external_attr=0o644<<16
        archive.writestr(info,(ROOT/file).read_bytes())
with zipfile.ZipFile(dst) as archive:
    assert archive.testzip() is None
print(f'{dst.name}: {dst.stat().st_size} bytes; SHA256 {hashlib.sha256(dst.read_bytes()).hexdigest()}')
