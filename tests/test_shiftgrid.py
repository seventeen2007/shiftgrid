import csv
import itertools
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path

import shiftgrid as sg

BASE=datetime(2027,1,4)
DEMO=Path(sg.__file__).parent/'demo'

def h(hour):
    return BASE+timedelta(hours=hour)

def model(staff_specs,shift_specs,avail_specs,assignments=()):
    staff={sid:sg.Staff(sid,sid,frozenset(roles),limit) for sid,roles,limit in staff_specs}
    shifts={sid:sg.Shift(sid,sid,h(a),h(b),role,n) for sid,a,b,role,n in shift_specs}
    availability={sid:sg.merge_windows([(h(a),h(b)) for a,b in avail_specs.get(sid,[])]) for sid in staff}
    return sg.Model(staff,shifts,availability,list(assignments))

def greedy_trap():
    return model(
        [('P0',['x'],180),('P1',['x'],180),('P2',['x'],360),('P3',['x'],180)],
        [('S0',9,10,'x',2),('S1',12,14,'x',1),('S2',13,16,'x',1),('S3',9,11,'x',1)],
        {'P0':[(7,16)],'P1':[(9,12)],'P2':[(7,13)],'P3':[(8,15)]})

def brute_optimum(m):
    """Independent exhaustive assignment-set enumeration for tiny instances."""
    jobs=list(m.shifts.values())
    staff=list(m.staff)
    sets=[list(itertools.chain.from_iterable(itertools.combinations(staff,k)
                         for k in range(min(job.required,len(staff))+1))) for job in jobs]
    best=0
    for combination in itertools.product(*sets):
        size=sum(len(x) for x in combination)
        if size<=best:
            continue
        # Independent validation, not using planner candidate or State functions.
        scheduled={p:[] for p in staff}
        valid=True
        for job,chosen in zip(jobs,combination):
            for p in chosen:
                person=m.staff[p]
                windows=m.availability[p]
                if job.role not in person.roles or not any(a<=job.start and job.end<=b for a,b in windows):
                    valid=False
                    break
                existing=scheduled[p]
                if any(job.start<other.end and other.start<job.end for other in existing):
                    valid=False
                    break
                # Random oracle fixture only covers one ISO week.
                total=sum(int((j.end-j.start).total_seconds()/60) for j in existing+[job])
                if total>person.weekly_minutes:
                    valid=False
                    break
                existing.append(job)
            if not valid:
                break
        if valid:
            best=size
    return best


class ParsingTest(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(sg.parse_time('2027-01-04T08:15'),h(8.25))
    def test_strict_time_format(self):
        for value in ('2027-1-4T8:00','2027-01-04 08:00','2027-01-04T08:00Z','2027-01-04T08:00:00'):
            with self.subTest(value=value),self.assertRaises(sg.GridError):
                sg.parse_time(value)
    def test_bad_date_and_year(self):
        for value in ('2027-02-30T08:00','9999-12-31T00:00','1899-12-31T00:00'):
            with self.subTest(value=value),self.assertRaises(sg.GridError):
                sg.parse_time(value)
    def test_end_and_duration(self):
        for a,b in [('2027-01-04T08:00','2027-01-04T08:00'),('2027-01-04T08:00','2027-01-05T08:01')]:
            with self.assertRaises(sg.GridError):sg.period(a,b,1440)
    def test_weekly_minutes_exact(self):
        self.assertEqual(sg.weekly_minutes('37.5'),2250)
        self.assertEqual(sg.weekly_minutes('168'),10080)
        for value in ('0','-1','169','0.001','NaN','1e3'):
            with self.subTest(value=value),self.assertRaises(sg.GridError):sg.weekly_minutes(value)
    def test_merge_adjacent_and_overlapping(self):
        self.assertEqual(sg.merge_windows([(h(8),h(12)),(h(11),h(13)),(h(13),h(17)),(h(19),h(20))]),
                         [(h(8),h(17)),(h(19),h(20))])
    def test_week_split(self):
        self.assertEqual(sg.week_parts(h(6*24+22),h(7*24+2)),{(2027,1):120,(2027,2):120})
    def test_iso_year_split(self):
        self.assertEqual(sg.week_parts(datetime(2027,1,3,23),datetime(2027,1,4,1)),
                         {(2026,53):60,(2027,1):60})
    def test_half_open_overlap(self):
        self.assertFalse(sg.overlaps(h(8),h(12),h(12),h(17)))
        self.assertTrue(sg.overlaps(h(8),h(12),h(11.99),h(17)))
    def test_ids_and_names(self):
        self.assertEqual(sg.valid_id('A-1','id'),'A-1')
        self.assertEqual(sg.valid_name('  Toko   Baru  ','name'),'Toko Baru')
        for value in ('','😀','=ID','abc x','A'*41):
            with self.subTest(value=value),self.assertRaises(sg.GridError):sg.valid_id(value,'id')
        with self.assertRaises(sg.GridError):sg.valid_name('A\nB','name')


class ConstraintTest(unittest.TestCase):
    def setUp(self):
        self.m=model([('A',['x'],240),('B',['y'],360)],
                     [('S1',8,10,'x',1),('S2',10,12,'x',1),('S3',9,11,'x',1),
                      ('S4',12,13,'x',1),('S5',8,10,'y',1)],
                     {'A':[(8,13)],'B':[(9,17)]})
        self.s=sg.State(self.m)
    def test_role(self):
        self.assertIn('missing role',self.s.reason('S1','B'))
    def test_availability(self):
        self.assertIn('outside availability',self.s.reason('S5','B'))
    def test_overlap(self):
        self.s.add('S1','A')
        self.assertIn('overlap',self.s.reason('S3','A'))
    def test_adjacent_accepted(self):
        self.s.add('S1','A')
        self.assertIsNone(self.s.reason('S2','A'))
    def test_weekly_limit(self):
        self.s.add('S1','A');self.s.add('S2','A')
        self.assertIn('weekly limit',self.s.reason('S4','A'))
    def test_duplicate(self):
        self.s.add('S1','A')
        self.assertEqual(self.s.reason('S1','A'),'already assigned')
    def test_unknown(self):
        self.assertIn('unknown',self.s.reason('missing','A'))
    def test_full(self):
        m=model([('A',['x'],300),('B',['x'],300)],[('S',8,9,'x',1)],{'A':[(8,10)],'B':[(8,10)]})
        s=sg.State(m);s.add('S','A')
        self.assertIn('full',s.reason('S','B'))
    def test_remove_restores_limits(self):
        self.s.add('S1','A');self.s.add('S2','A');self.s.remove('S2','A')
        self.assertIsNone(self.s.reason('S4','A'))
    def test_gap_coverage(self):
        m=model([('A',['x'],600)],[('S',8,12,'x',1)],{'A':[(8,9),(10,12)]})
        self.assertIn('outside',sg.State(m).reason('S','A'))
    def test_cross_week_hours(self):
        m=model([('A',['x'],120)],[('S',6*24+22,7*24+2,'x',1)],{'A':[(6*24+20,7*24+4)]})
        s=sg.State(m);self.assertIsNone(s.reason('S','A'));s.add('S','A')
        self.assertEqual(dict(s.weekly['A']),{(2027,1):120,(2027,2):120})
    def test_cross_week_rejected_by_either_week(self):
        m=model([('A',['x'],120)],[('S',6*24+21,7*24+1,'x',1)],{'A':[(6*24+20,7*24+4)]})
        self.assertIn('weekly limit',sg.State(m).reason('S','A'))


class PlannerTest(unittest.TestCase):
    def test_search_recovers_from_greedy_trap(self):
        m=greedy_trap();p=sg.make_plan(m)
        self.assertEqual(p.missing,0)
        self.assertEqual(len(p.additions),5)
        self.assertGreater(p.explored,0)
        self.assertTrue(p.exhaustive)
        m.assignments=[(s,a,'auto') for s,a in p.additions]
        self.assertFalse(sg.load_state(m)[1])
    def test_budget_limited_best_found(self):
        p=sg.make_plan(greedy_trap(),1)
        self.assertFalse(p.exhaustive)
        self.assertGreaterEqual(len(p.additions),1)
        self.assertGreater(p.missing,0)
    def test_infeasible_proves_partial(self):
        m=model([('A',['x'],60)],[('S1',8,9,'x',1),('S2',9,10,'x',1)],{'A':[(8,11)]})
        p=sg.make_plan(m)
        self.assertEqual(len(p.additions),1)
        self.assertEqual(p.missing,1)
        self.assertTrue(p.exhaustive)
    def test_different_roles_infeasible(self):
        m=model([('A',['x'],600)],[('S',8,9,'y',1)],{'A':[(8,12)]})
        p=sg.make_plan(m);self.assertEqual(p.missing,1);self.assertTrue(p.exhaustive)
    def test_existing_invalid_rejected(self):
        m=model([('A',['x'],60)],[('S',8,10,'x',1)],{'A':[(8,12)]},[('S','A','manual')])
        with self.assertRaisesRegex(sg.GridError,'invalid'):sg.make_plan(m)
    def test_existing_preserved(self):
        m=model([('A',['x'],600),('B',['x'],600)],[('S',8,10,'x',2)],
                {'A':[(8,12)],'B':[(8,12)]},[('S','B','manual')])
        p=sg.make_plan(m);self.assertEqual(p.additions,(('S','A'),))
    def test_deterministic(self):
        self.assertEqual(sg.make_plan(greedy_trap()),sg.make_plan(greedy_trap()))
    def test_max_slots(self):
        m=model([('A',['x'],600)],[('S1',8,9,'x',100),('S2',9,10,'x',81)],{'A':[(8,12)]})
        with self.assertRaisesRegex(sg.GridError,'batch limit'):sg.make_plan(m)
    def test_randomized_small_models_match_independent_oracle(self):
        r=random.Random(2601)
        for i in range(50):
            staff=[(f'P{x}',[r.choice(['x','y'])] if r.random()<.4 else ['x','y'],
                    r.choice([120,180,240,360])) for x in range(3)]
            shifts=[]
            for j in range(3):
                a=r.randint(8,12);b=a+r.randint(1,3)
                shifts.append((f'S{j}',a,b,r.choice(['x','y']),r.choice([1,2])))
            avail={p[0]:[(r.randint(7,10),r.randint(12,16))] for p in staff}
            m=model(staff,shifts,avail)
            plan=sg.make_plan(m,200000)
            with self.subTest(case=i):
                self.assertTrue(plan.exhaustive)
                self.assertEqual(len(plan.additions),brute_optimum(m))
                m.assignments=[(s,a,'auto') for s,a in plan.additions]
                self.assertEqual(sg.load_state(m)[1],[])


class PersistenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.dir=Path(self.tmp.name)
        self.db=self.dir/'roster.sqlite3'
        self.conn=sg.connect(self.db);sg.init(self.conn)
    def tearDown(self):
        self.conn.close();self.tmp.cleanup()
    def load_demo(self,replace=False):
        return sg.load_csv(self.conn,DEMO/'staff.csv',DEMO/'availability.csv',DEMO/'shifts.csv',replace)
    def cli(self,*args,db=None):
        return subprocess.run([sys.executable,str(Path(sg.__file__)),'--db',str(db or self.db),*map(str,args)],capture_output=True,text=True)
    def test_load_and_repeat_no_overwrite(self):
        self.assertEqual(self.load_demo(),(5,13,7))
        with self.assertRaises(sg.GridError):self.load_demo()
        self.assertEqual(len(sg.get_model(self.conn).staff),5)
    def test_bad_replace_is_atomic(self):
        self.load_demo();sg.assign(self.conn,'S01','B02')
        invalid=self.dir/'bad.csv';invalid.write_text('shift_id,name,start,end,role,required\nX,Bad,2027-01-04T10:00,2027-01-04T09:00,cashier,2\n')
        with self.assertRaises(sg.GridError):
            sg.load_csv(self.conn,DEMO/'staff.csv',DEMO/'availability.csv',invalid,True)
        self.assertEqual(sg.get_model(self.conn).assignments,[('S01','B02','manual')])
    def test_replace_removes_old_assignments(self):
        self.load_demo();sg.assign(self.conn,'S01','B02');self.load_demo(True)
        self.assertEqual(sg.get_model(self.conn).assignments,[])
    def test_unknown_staff_in_availability(self):
        bad=self.dir/'bad.csv';bad.write_text('staff_id,start,end\nNO,2027-01-04T08:00,2027-01-04T09:00')
        with self.assertRaisesRegex(sg.GridError,'Unknown staff'):
            sg.load_csv(self.conn,DEMO/'staff.csv',bad,DEMO/'shifts.csv')
        self.assertEqual(len(sg.get_model(self.conn).staff),0)
    def test_duplicate_availability_merges(self):
        path=self.dir/'availability.csv'
        text=(DEMO/'availability.csv').read_text()
        path.write_text(text+text.splitlines()[1]+'\n')
        self.assertEqual(sg.load_csv(self.conn,DEMO/'staff.csv',path,DEMO/'shifts.csv'),(5,13,7))
    def test_duplicate_staff_rejected(self):
        path=self.dir/'staff.csv';text=(DEMO/'staff.csv').read_text();path.write_text(text+text.splitlines()[1]+'\n')
        with self.assertRaisesRegex(sg.GridError,'Duplicate staff'):
            sg.load_csv(self.conn,path,DEMO/'availability.csv',DEMO/'shifts.csv')
    def test_assign_rejects_unqualified_and_keeps_db(self):
        self.load_demo()
        with self.assertRaises(sg.GridError):sg.assign(self.conn,'S02','B02')
        self.assertEqual(sg.get_model(self.conn).assignments,[])
    def test_unassign_missing(self):
        self.load_demo()
        with self.assertRaises(sg.GridError):sg.unassign(self.conn,'S01','B02')
    def test_plan_dry_run_and_idempotency(self):
        self.load_demo();sg.assign(self.conn,'S01','B02')
        p=sg.apply_plan(self.conn,25000,True)
        self.assertEqual(len(sg.get_model(self.conn).assignments),1)
        self.assertEqual(sg.apply_plan(self.conn,25000,False),p)
        self.assertEqual(len(sg.get_model(self.conn).assignments),11)
        self.assertEqual(sg.apply_plan(self.conn,25000,False).additions,())
        sg.unassign(self.conn,'S01','B02')
        self.assertEqual(len(sg.get_model(self.conn).assignments),10)
    def test_export_partial_and_no_overwrite(self):
        self.load_demo();sg.assign(self.conn,'S01','B02')
        output=self.dir/'out.csv';sg.export_csv(sg.get_model(self.conn),output)
        with output.open(newline='') as f: rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),11)
        self.assertEqual(sum(r['status']=='UNFILLED' for r in rows),10)
        self.assertEqual(sum(r['source']=='manual' for r in rows),1)
        with self.assertRaises(sg.GridError):sg.export_csv(sg.get_model(self.conn),output)
    def test_csv_injection_safe(self):
        self.load_demo()
        self.conn.execute("UPDATE staff SET name='=2+2' WHERE id='B02'")
        sg.assign(self.conn,'S01','B02');out=self.dir/'x.csv';sg.export_csv(sg.get_model(self.conn),out)
        with out.open(newline='') as f: rows=list(csv.DictReader(f))
        self.assertEqual(next(r['staff_name'] for r in rows if r['staff_id']=='B02'),"'=2+2")
    def test_invalid_assignment_detected_after_direct_db_write(self):
        self.load_demo();self.conn.execute("INSERT INTO assignments VALUES('S02','B02','manual')")
        result=self.cli('validate')
        self.assertEqual(result.returncode,2)
        self.assertIn('VIOLATION',result.stdout)
        with self.assertRaises(sg.GridError):sg.export_csv(sg.get_model(self.conn),self.dir/'out.csv')
    def test_foreign_keys(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO assignments VALUES('missing','missing','manual')")
    def test_database_not_overwritten_as_export(self):
        path=self.dir/'roster.csv';conn=sg.connect(path);sg.init(conn)
        sg.load_csv(conn,DEMO/'staff.csv',DEMO/'availability.csv',DEMO/'shifts.csv');conn.close()
        r=self.cli('export',path,'--overwrite',db=path)
        self.assertEqual(r.returncode,2);self.assertTrue(path.read_bytes().startswith(b'SQLite format 3'))
    def test_missing_db_does_not_create(self):
        path=self.dir/'missing.sqlite3';r=self.cli('validate',db=path)
        self.assertEqual(r.returncode,2);self.assertFalse(path.exists())
    def test_refuse_unrelated_database(self):
        other=self.dir/'other.sqlite3';c=sqlite3.connect(other);c.execute('CREATE TABLE other(data TEXT)');c.commit();c.close()
        r=self.cli('init',db=other);self.assertEqual(r.returncode,2)
    def test_actual_cli_end_to_end(self):
        path=self.dir/'endtoend.sqlite3';out=self.dir/'result.csv'
        commands=[
            (('init',),0), (('load','--staff',DEMO/'staff.csv','--availability',DEMO/'availability.csv','--shifts',DEMO/'shifts.csv'),0),
            (('validate',),1),(('assign','S01','B02'),0),(('plan','--dry-run'),0),
            (('plan',),0),(('validate',),0),(('export',out),0),(('plan',),0)]
        for args,code in commands:
            with self.subTest(cmd=args):
                r=self.cli(*args,db=path);self.assertEqual(r.returncode,code,r.stderr)
        self.assertEqual(out.read_bytes(),(DEMO/'roster.csv').read_bytes())


if __name__=='__main__':
    unittest.main()
