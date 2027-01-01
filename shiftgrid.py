#!/usr/bin/env python3
"""ShiftGrid: deterministic, offline staff roster planning with SQLite."""
from __future__ import annotations
import argparse
import csv
import math
import os
import re
import sqlite3
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

VERSION = '1.0.0'
ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,39}\Z')
TIME_RE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\Z')
MAX_SLOTS = 180
SCHEMA = """
CREATE TABLE IF NOT EXISTS staff (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, weekly_minutes INTEGER NOT NULL
 CHECK(weekly_minutes BETWEEN 1 AND 10080)
);
CREATE TABLE IF NOT EXISTS roles (
 staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
 role TEXT NOT NULL, PRIMARY KEY(staff_id,role)
);
CREATE TABLE IF NOT EXISTS availability (
 staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
 start TEXT NOT NULL, end TEXT NOT NULL CHECK(start<end),
 PRIMARY KEY(staff_id,start,end)
);
CREATE TABLE IF NOT EXISTS shifts (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, start TEXT NOT NULL,
 end TEXT NOT NULL CHECK(start<end), role TEXT NOT NULL,
 required INTEGER NOT NULL CHECK(required BETWEEN 1 AND 100)
);
CREATE TABLE IF NOT EXISTS assignments (
 shift_id TEXT NOT NULL REFERENCES shifts(id) ON DELETE CASCADE,
 staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
 source TEXT NOT NULL CHECK(source IN ('manual','auto')),
 PRIMARY KEY(shift_id,staff_id)
);
CREATE INDEX IF NOT EXISTS availability_staff ON availability(staff_id,start);
CREATE INDEX IF NOT EXISTS assignments_staff ON assignments(staff_id);
PRAGMA user_version=1;
"""


class GridError(ValueError):
    pass


@dataclass(frozen=True)
class Staff:
    id: str
    name: str
    roles: frozenset[str]
    weekly_minutes: int


@dataclass(frozen=True)
class Shift:
    id: str
    name: str
    start: datetime
    end: datetime
    role: str
    required: int


@dataclass
class Model:
    staff: dict[str, Staff]
    shifts: dict[str, Shift]
    availability: dict[str, list[tuple[datetime, datetime]]]
    assignments: list[tuple[str, str, str]]


@dataclass(frozen=True)
class Plan:
    additions: tuple[tuple[str, str], ...]
    missing: int
    explored: int
    exhaustive: bool


def valid_id(raw, label):
    raw = raw.strip()
    if not ID_RE.fullmatch(raw):
        raise GridError(f'{label}: use 1-40 ASCII letters/digits/._- (starts alphanumeric).')
    return raw


def valid_name(raw, label):
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise GridError(f'{label}: no control characters.')
    raw = ' '.join(raw.split())
    if not 1 <= len(raw) <= 100:
        raise GridError(f'{label}: required, max 100 characters.')
    return raw


def parse_time(raw):
    raw = raw.strip()
    if not TIME_RE.fullmatch(raw):
        raise GridError(f'Invalid local datetime {raw!r}; use YYYY-MM-DDTHH:MM.')
    try:
        value = datetime.strptime(raw, '%Y-%m-%dT%H:%M')
        if not 1900 <= value.year <= 2100:
            raise GridError('Supported planning years are 1900-2100.')
        return value
    except GridError:
        raise
    except ValueError as err:
        raise GridError(f'Invalid date/time {raw!r}.') from err


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M')


def minutes(start, end):
    return int((end-start).total_seconds() // 60)


def period(raw_start, raw_end, max_minutes):
    start, end = parse_time(raw_start), parse_time(raw_end)
    if not 0 < minutes(start, end) <= max_minutes:
        raise GridError(f'End must follow start; duration must be at most {max_minutes} minutes.')
    return start, end


def weekly_minutes(raw):
    raw = raw.strip()
    if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,4})?', raw):
        raise GridError('max_weekly_hours must be decimal hours between 0 and 168.')
    try:
        value = Decimal(raw) * 60
        if value != value.to_integral_value() or not 1 <= value <= 10080:
            raise GridError('max_weekly_hours must equal 1-10080 whole minutes.')
        return int(value)
    except InvalidOperation as err:
        raise GridError('Invalid max_weekly_hours.') from err


def positive_int(raw, limit, label):
    raw = raw.strip()
    if not re.fullmatch(r'[0-9]{1,6}', raw) or not 1 <= int(raw) <= limit:
        raise GridError(f'{label} must be an integer 1-{limit}.')
    return int(raw)


def csv_rows(path, fields):
    path = Path(path)
    if path.stat().st_size > 5_000_000:
        raise GridError(f'{path}: CSV exceeds 5 MB.')
    try:
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.reader(f, strict=True)
            header = next(reader, [])
            if tuple(h.strip() for h in header) != fields:
                raise GridError(f'{path}: expected header {",".join(fields)}.')
            for row in reader:
                if not row or all(not x.strip() for x in row):
                    continue
                if len(row) != len(fields):
                    raise GridError(f'{path}:{reader.line_num}: expected {len(fields)} columns.')
                try:
                    yield reader.line_num, [x.strip() for x in row]
                except ValueError as err:
                    raise GridError(f'{path}:{reader.line_num}: {err}') from err
    except (UnicodeError,csv.Error) as err:
        raise GridError(f'{path}: invalid UTF-8 CSV: {err}') from err


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def check_schema(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {'staff','roles','availability','shifts','assignments'}
    if conn.execute('PRAGMA user_version').fetchone()[0] != 1 or not expected <= tables:
        raise GridError('Database is missing ShiftGrid schema or unsupported version; run init on a new file.')


def init(conn):
    current = conn.execute('PRAGMA user_version').fetchone()[0]
    tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    if current == 1:
        check_schema(conn)
        return
    if current != 0 or tables:
        raise GridError('Refusing to initialize an unrelated or unsupported database.')
    conn.executescript('BEGIN IMMEDIATE;'+SCHEMA+'COMMIT;')


def load_csv(conn, staff_file, availability_file, shifts_file, replace=False):
    """Validate every input in memory; publish all three datasets atomically."""
    people = {}
    windows = set()
    jobs = {}
    for line, row in csv_rows(staff_file, ('staff_id','name','roles','max_weekly_hours')):
        try:
            sid = valid_id(row[0], 'staff_id')
            if sid in people:
                raise GridError(f'Duplicate staff_id {sid}.')
            roles = frozenset(valid_id(r, 'role') for r in row[2].split('|'))
            people[sid] = Staff(sid, valid_name(row[1], 'name'), roles, weekly_minutes(row[3]))
        except GridError as err:
            raise GridError(f'{staff_file}:{line}: {err}') from err
    for line, row in csv_rows(availability_file, ('staff_id','start','end')):
        try:
            sid = valid_id(row[0], 'staff_id')
            if sid not in people:
                raise GridError(f'Unknown staff {sid}.')
            a,b = period(row[1],row[2], 31*24*60)
            windows.add((sid,iso(a),iso(b)))  # exact repeats consolidate
        except GridError as err:
            raise GridError(f'{availability_file}:{line}: {err}') from err
    for line, row in csv_rows(shifts_file, ('shift_id','name','start','end','role','required')):
        try:
            sid = valid_id(row[0],'shift_id')
            if sid in jobs:
                raise GridError(f'Duplicate shift_id {sid}.')
            a,b = period(row[2],row[3],24*60)
            role = valid_id(row[4],'role')
            jobs[sid] = Shift(sid,valid_name(row[1],'name'),a,b,role,positive_int(row[5],100,'required'))
        except GridError as err:
            raise GridError(f'{shifts_file}:{line}: {err}') from err
    if not people or not jobs:
        raise GridError('Staff and shifts CSVs must each have at least one row.')
    conn.execute('BEGIN IMMEDIATE')
    try:
        check_schema(conn)
        existing = sum(conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                       for table in ('staff','shifts','assignments'))
        if existing and not replace:
            raise GridError('Database already has data. Use --replace only to replace all staff, shifts and assignments.')
        if replace:
            conn.execute('DELETE FROM shifts')
            conn.execute('DELETE FROM staff')
        conn.executemany('INSERT INTO staff VALUES(?,?,?)',
                         ((p.id,p.name,p.weekly_minutes) for p in people.values()))
        conn.executemany('INSERT INTO roles VALUES(?,?)',
                         ((p.id,r) for p in people.values() for r in sorted(p.roles)))
        conn.executemany('INSERT INTO availability VALUES(?,?,?)',sorted(windows))
        conn.executemany('INSERT INTO shifts VALUES(?,?,?,?,?,?)',
                         ((s.id,s.name,iso(s.start),iso(s.end),s.role,s.required) for s in jobs.values()))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(people),len(windows),len(jobs)


def merge_windows(windows):
    merged = []
    for a,b in sorted(windows):
        if merged and a <= merged[-1][1]:
            last_a,last_b = merged[-1]
            merged[-1] = (last_a,max(last_b,b))
        else:
            merged.append((a,b))
    return merged


def get_model(conn):
    check_schema(conn)
    roles = defaultdict(set)
    for row in conn.execute('SELECT * FROM roles ORDER BY staff_id,role'):
        roles[row['staff_id']].add(row['role'])
    staff = {r['id']: Staff(r['id'],r['name'],frozenset(roles[r['id']]),r['weekly_minutes'])
             for r in conn.execute('SELECT * FROM staff ORDER BY id')}
    shifts = {}
    for r in conn.execute('SELECT * FROM shifts ORDER BY start,id'):
        a,b = period(r['start'],r['end'],24*60)
        shifts[r['id']] = Shift(r['id'],r['name'],a,b,r['role'],r['required'])
    windows = defaultdict(list)
    for r in conn.execute('SELECT * FROM availability'):
        a,b = period(r['start'],r['end'],31*24*60)
        windows[r['staff_id']].append((a,b))
    availability = {s:merge_windows(windows[s]) for s in staff}
    assignments = [(r['shift_id'],r['staff_id'],r['source'])
                   for r in conn.execute('SELECT * FROM assignments ORDER BY shift_id,staff_id')]
    return Model(staff,shifts,availability,assignments)


def week_parts(start,end):
    """Split duration at local Monday 00:00; ISO year/week handles year transitions."""
    result = {}
    cursor = start
    while cursor < end:
        year,week,_ = cursor.isocalendar()
        monday = datetime.combine(cursor.date()-timedelta(days=cursor.weekday()),datetime.min.time())
        stop = min(end,monday+timedelta(days=7))
        result[year,week] = result.get((year,week),0)+minutes(cursor,stop)
        cursor = stop
    return result


def overlaps(a,b,c,d):
    return max(a,c) < min(b,d)


class State:
    def __init__(self, model):
        self.model = model
        self.by_staff = defaultdict(set)
        self.by_shift = defaultdict(set)
        self.weekly = defaultdict(lambda:defaultdict(int))
        self.total = defaultdict(int)

    def reason(self, shift_id, staff_id):
        m = self.model
        if staff_id not in m.staff or shift_id not in m.shifts:
            return 'unknown staff or shift'
        person,job = m.staff[staff_id],m.shifts[shift_id]
        if staff_id in self.by_shift[shift_id]:
            return 'already assigned'
        if len(self.by_shift[shift_id]) >= job.required:
            return 'shift already full'
        if job.role not in person.roles:
            return f'missing role {job.role}'
        if not any(a<=job.start and job.end<=b for a,b in m.availability[staff_id]):
            return 'outside availability'
        for other_id in self.by_staff[staff_id]:
            other = m.shifts[other_id]
            if overlaps(job.start,job.end,other.start,other.end):
                return f'overlap with {other_id}'
        for key,value in week_parts(job.start,job.end).items():
            if self.weekly[staff_id][key]+value > person.weekly_minutes:
                return f'weekly limit exceeded ({key[0]}-W{key[1]:02})'
        return None

    def add(self,shift_id,staff_id):
        job = self.model.shifts[shift_id]
        self.by_staff[staff_id].add(shift_id)
        self.by_shift[shift_id].add(staff_id)
        for key,value in week_parts(job.start,job.end).items():
            self.weekly[staff_id][key] += value
        self.total[staff_id] += minutes(job.start,job.end)

    def remove(self,shift_id,staff_id):
        job = self.model.shifts[shift_id]
        self.by_staff[staff_id].remove(shift_id)
        self.by_shift[shift_id].remove(staff_id)
        for key,value in week_parts(job.start,job.end).items():
            self.weekly[staff_id][key] -= value
        self.total[staff_id] -= minutes(job.start,job.end)


def load_state(model):
    state = State(model)
    errors = []
    for shift_id, staff_id, source in model.assignments:
        reason = state.reason(shift_id,staff_id)
        if reason:
            errors.append(f'{shift_id}/{staff_id}: {reason}')
        if shift_id in model.shifts and staff_id in model.staff:
            state.add(shift_id,staff_id)
    return state,errors


def coverage(state):
    return {sid:max(0,job.required-len(state.by_shift[sid]))
            for sid,job in state.model.shifts.items()}


def make_plan(model, max_nodes=25000):
    """Bounded branch-and-bound; maximize filled slots; preserve existing assignments."""
    if not 1 <= max_nodes <= 200000:
        raise GridError('max_nodes must be 1-200000.')
    state,errors = load_state(model)
    if errors:
        raise GridError('Existing assignments are invalid: '+ '; '.join(errors))
    missing = coverage(state)
    total_missing = sum(missing.values())
    if total_missing > MAX_SLOTS:
        raise GridError(f'{total_missing} open slots exceed the planner batch limit {MAX_SLOTS}.')
    if not total_missing:
        return Plan((),0,0,True)
    # Candidate pool is constant for roles & availability, reducing search cost.
    pools = {sid:tuple(p.id for p in model.staff.values() if job.role in p.roles
                      and any(a<=job.start and job.end<=b for a,b in model.availability[p.id]))
             for sid,job in model.shifts.items()}
    # Search one shift all remaining slots at a time; higher pressure first.
    order = sorted((sid for sid,n in missing.items() if n),key=lambda sid:
                   (len(pools[sid])-missing[sid],len(pools[sid]),model.shifts[sid].start,sid))
    best = []
    explored = 0
    cutoff = False

    def options(sid, floor=''):
        return sorted((p for p in pools[sid] if p>floor and not state.reason(sid,p)),
                      key=lambda p:(state.total[p],p))

    # Deterministic greedy seed: provides a usable anytime result even with tiny search budget.
    seed=[]
    for sid in order:
        for _ in range(missing[sid]):
            picks = options(sid)
            if not picks:
                break
            p = picks[0]
            state.add(sid,p)
            seed.append((sid,p))
    best = seed.copy()
    for sid,p in reversed(seed):
        state.remove(sid,p)
    if len(best)==total_missing:
        return Plan(tuple(best),0,0,True)

    suffix = [0]*(len(order)+1)
    for i in range(len(order)-1,-1,-1):
        suffix[i]=suffix[i+1]+missing[order[i]]
    working=[]

    def search(i, remaining, floor):
        nonlocal best,explored,cutoff
        if len(working)>len(best):
            best=working.copy()
        if len(best)==total_missing or i==len(order):
            return
        if len(working)+remaining+suffix[i+1]<=len(best):
            return
        if explored>=max_nodes:
            cutoff=True
            return
        explored+=1
        sid=order[i]
        if remaining:
            # Lexical floor removes permutations of the same staff set; option order still favors lower load.
            for p in options(sid,floor):
                state.add(sid,p)
                working.append((sid,p))
                search(i,remaining-1,p)
                working.pop()
                state.remove(sid,p)
                if len(best)==total_missing or cutoff:
                    return
        # Leave the remaining slots of this shift empty and explore later shifts.
        if i+1<len(order):
            search(i+1,missing[order[i+1]],'')
    search(0,missing[order[0]],'')
    return Plan(tuple(best),total_missing-len(best),explored,not cutoff or len(best)==total_missing)


def assign(conn,shift_id,staff_id):
    conn.execute('BEGIN IMMEDIATE')
    try:
        state,errors=load_state(get_model(conn))
        if errors:
            raise GridError('Invalid existing assignments: '+'; '.join(errors))
        reason=state.reason(shift_id,staff_id)
        if reason:
            raise GridError(f'{shift_id}/{staff_id}: {reason}.')
        conn.execute('INSERT INTO assignments VALUES(?,?,?)',(shift_id,staff_id,'manual'))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def unassign(conn,shift_id,staff_id):
    conn.execute('BEGIN IMMEDIATE')
    try:
        check_schema(conn)
        cur=conn.execute('DELETE FROM assignments WHERE shift_id=? AND staff_id=?',(shift_id,staff_id))
        if cur.rowcount!=1:
            raise GridError('Assignment not found.')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def apply_plan(conn,max_nodes,dry_run):
    conn.execute('BEGIN IMMEDIATE')
    try:
        plan=make_plan(get_model(conn),max_nodes)
        if dry_run:
            conn.rollback()
        else:
            conn.executemany('INSERT INTO assignments VALUES(?,?,?)',
                             ((sid,p,'auto') for sid,p in plan.additions))
            conn.commit()
        return plan
    except BaseException:
        conn.rollback()
        raise


def safe_csv(s):
    s=str(s)
    if s.startswith(('=','+','-','@','\t','\r')):
        return "'"+s
    return s


def export_csv(model,path,overwrite=False):
    path=Path(path)
    if path.suffix.lower() != '.csv':
        raise GridError('Output must end with .csv.')
    if path.exists() and not overwrite:
        raise GridError('Output already exists. Use --overwrite to replace.')
    state,errors=load_state(model)
    if errors:
        raise GridError('Refusing to export invalid assignments: '+'; '.join(errors))
    sources={(shift,staff):source for shift,staff,source in model.assignments}
    fd,name=tempfile.mkstemp(dir=path.parent,prefix='.shiftgrid-',suffix='.csv')
    temp=Path(name)
    try:
        with os.fdopen(fd,'w',encoding='utf-8',newline='') as f:
            writer=csv.writer(f,lineterminator='\n')
            writer.writerow(('shift_id','shift_name','start','end','role','slot','staff_id','staff_name','status','source'))
            for sid,job in sorted(model.shifts.items(),key=lambda x:(x[1].start,x[0])):
                assigned=sorted(state.by_shift[sid])
                for slot in range(job.required):
                    person=assigned[slot] if slot<len(assigned) else ''
                    fields=(sid,job.name,iso(job.start),iso(job.end),job.role,slot+1,
                            person,model.staff[person].name if person else '',
                            'ASSIGNED' if person else 'UNFILLED',sources.get((sid,person),''))
                    writer.writerow(tuple(safe_csv(x) for x in fields))
        if overwrite:
            os.replace(temp,path)
        else:
            os.link(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def show_validation(model):
    state,errors=load_state(model)
    missing=coverage(state)
    filled=sum(s.required-missing[s.id] for s in model.shifts.values())
    required=sum(s.required for s in model.shifts.values())
    print(f'{filled}/{required} slots covered; {sum(missing.values())} unfilled; {len(errors)} hard violations.')
    for e in errors:
        print('VIOLATION:',e)
    for sid,n in missing.items():
        if n:
            print(f'UNFILLED {sid}: {n}')
    return 2 if errors else 1 if any(missing.values()) else 0


def main(argv=None):
    p=argparse.ArgumentParser(description='Offline staff shift planner with SQLite.')
    p.add_argument('--db',type=Path,default=Path('shiftgrid.sqlite3'),help='local SQLite path')
    p.add_argument('--version',action='version',version=VERSION)
    commands=p.add_subparsers(dest='command',required=True)
    commands.add_parser('init')
    load=commands.add_parser('load',help='import all three CSVs atomically')
    load.add_argument('--staff',type=Path,required=True);load.add_argument('--availability',type=Path,required=True)
    load.add_argument('--shifts',type=Path,required=True);load.add_argument('--replace',action='store_true')
    for verb in ('assign','unassign'):
        c=commands.add_parser(verb);c.add_argument('shift_id');c.add_argument('staff_id')
    plan=commands.add_parser('plan')
    plan.add_argument('--max-nodes',type=int,default=25000);plan.add_argument('--dry-run',action='store_true')
    commands.add_parser('validate')
    status=commands.add_parser('status')
    exp=commands.add_parser('export');exp.add_argument('output',type=Path);exp.add_argument('--overwrite',action='store_true')
    args=p.parse_args(argv)
    conn=None
    try:
        if args.command!='init' and not args.db.is_file():
            raise GridError('Database not found; run init first.')
        conn=connect(args.db)
        if args.command=='init':
            init(conn);print('Database initialized.');return 0
        check_schema(conn)
        if args.command=='load':
            counts=load_csv(conn,args.staff,args.availability,args.shifts,args.replace)
            print(f'Loaded {counts[0]} staff, {counts[1]} availability windows, {counts[2]} shifts.');return 0
        if args.command=='assign':
            assign(conn,args.shift_id,args.staff_id);print('Assigned.');return 0
        if args.command=='unassign':
            unassign(conn,args.shift_id,args.staff_id);print('Assignment removed.');return 0
        if args.command=='plan':
            result=apply_plan(conn,args.max_nodes,args.dry_run)
            print(f'{"Proposed" if args.dry_run else "Added"} {len(result.additions)} assignments; {result.missing} slots remain; search nodes {result.explored}; {"optimal slot count" if result.exhaustive else "search budget reached; best found"}.')
            for sid,pid in result.additions:
                print(f'{sid} -> {pid}')
            return int(bool(result.missing))
        # Coherent read snapshot across tables.
        conn.execute('BEGIN')
        model=get_model(conn)
        if args.command=='validate':
            return show_validation(model)
        if args.command=='status':
            rc=show_validation(model)
            state,_=load_state(model)
            for person in model.staff.values():
                for (year,week),n in sorted(state.weekly[person.id].items()):
                    if n:
                        print(f'{person.id} {year}-W{week:02}: {n/60:.2f}/{person.weekly_minutes/60:.2f} h')
            return rc
        if args.command=='export':
            if args.output.resolve() == args.db.resolve() or (args.output.exists() and os.path.samefile(args.output,args.db)):
                raise GridError('Export destination cannot be the database itself.')
            export_csv(model,args.output,args.overwrite);print(f'Exported {args.output}.');return 0
        raise AssertionError('unreachable')
    except (GridError,OSError,sqlite3.Error) as err:
        print(f'Error: {err}',file=sys.stderr);return 2
    finally:
        if conn is not None:
            conn.close()


if __name__=='__main__':
    sys.exit(main())
