"""Business expectations exercised through HTTP, independent of implementation helpers."""
import csv
from datetime import datetime, timezone
from importlib import import_module
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from pypdf import PdfReader
from sqlalchemy import create_engine, select
from tests import test_api as support
from app.core.database import init_db
from app.models.api import Scores
from app.models.fee import Fee, FeePayment
from app.models.marks import Marks
from app.models.request_receipt import RequestReceipt

SUBJECTS=tuple(Scores.model_fields)

def pdf_text(response):
    if response.status_code != 200:
        raise AssertionError(response.text)
    reader=PdfReader(BytesIO(response.content))
    return '\n'.join(page.extract_text() for page in reader.pages), reader

class BusinessRulesTests(unittest.TestCase):
    setUpClass=support.ApiTests.__dict__['setUpClass']
    tearDownClass=support.ApiTests.__dict__['tearDownClass']
    setUp=support.ApiTests.setUp
    teacher_token=support.ApiTests.teacher_token
    admin_token=support.ApiTests.admin_token
    learner=support.ApiTests.learner
    fee=support.ApiTests.fee
    submit=support.ApiTests.submit

    def marks(self, token, year=2026, term=3, cls='7'):
        response=self.client.get(f'/marks?academic_year={year}&term={term}&class_name={cls}',headers=support.headers(token))
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['items']

    def test_subject_totals_averages_comments_and_competition_ties(self):
        teacher=self.teacher_token()
        a,b,c=[self.learner(teacher,name) for name in ('Zulu','Alpha','Lower')]
        score=lambda learner, value: support.mark_payload(learner,**dict.fromkeys(SUBJECTS,value))
        result=self.submit(teacher,[score(a,80),score(b,80),score(c,60)])
        self.assertEqual(result.status_code,200,result.text)
        rows={row['learner_id']:row for row in self.marks(teacher)}
        self.assertEqual([(rows[key]['total'],rows[key]['average'],rows[key]['rank']) for key in (a,b,c)],[(720,80,1),(720,80,1),(540,60,3)])
        self.assertEqual(rows[a]['status'],'EE2'); self.assertEqual(rows[c]['status'],'ME1')
        # Editing an existing learner breaks the tie and recalculates everyone's rank.
        before=rows[c]['id']
        self.assertEqual(self.submit(teacher,[score(c,90)]).status_code,200)
        rows={row['learner_id']:row for row in self.marks(teacher)}
        self.assertEqual(rows[c]['id'],before)
        self.assertEqual([rows[key]['rank'] for key in (c,a,b)],[1,2,2])
        self.assertEqual(len(rows),3)

    def test_unequal_subjects_use_all_nine_scores_and_export_comments(self):
        teacher=self.teacher_token(); learner=self.learner(teacher)
        values=dict(zip(SUBJECTS,[100,90,80,70,60,50,40,30,20]))
        result=self.submit(teacher,[support.mark_payload(learner,**values)]).json()['results'][0]
        self.assertEqual((result['total'],result['average'],result['status']),(540,60,'ME1'))
        csv_response=self.client.get('/marks/export?academic_year=2026&term=3',headers=support.headers(teacher))
        row=next(csv.DictReader(StringIO(csv_response.text)))
        for column, comment in [('Mathematics Comment','EE1'),('Pretechnical Comment','EE2'),('CRE Comment','EE2'),('Agriculture Comment','EE2'),('Integrated Science Comment','ME1'),('Social Studies Comment','ME2'),('English Comment','AE1'),('Kiswahili Comment','AE2'),('Creative Arts Comment','BE1')]:
            self.assertEqual(row[column],comment,column)

    def test_year_term_and_class_separation_in_marks_fees_and_reports(self):
        teacher=self.teacher_token(); admin=self.admin_token(); learner=self.learner(teacher)
        contexts=[(2025,3,'7',10,100),(2026,1,'7',20,200),(2026,3,'7',80,300),(2026,3,'8',90,400)]
        for year,term,cls,score,charge in contexts:
            self.assertEqual(self.submit(teacher,[support.mark_payload(learner,academic_year=year,term=term,class_name=cls,**dict.fromkeys(SUBJECTS,score))]).status_code,200)
            response=self.client.post('/fees',headers=support.headers(admin),json={'learner_id':learner,'grade':cls,'academic_year':year,'term':term,'school_required':charge})
            self.assertEqual(response.status_code,200,response.text)
        for year,term,cls,score,charge in contexts:
            rows=self.marks(teacher,year,term,cls)
            self.assertEqual(len(rows),1); self.assertEqual(rows[0]['average'],score); self.assertEqual(rows[0]['rank'],1)
            report=self.client.get(f'/reports/learner/{learner}?academic_year={year}&term={term}&class_name={cls}',headers=support.headers(admin)).json()
            self.assertEqual(report['marks']['average'],score); self.assertEqual(report['fees']['total_required'],charge)
        with self.Session() as db: self.assertEqual(db.query(Marks).count(),4); self.assertEqual(db.query(Fee).count(),4)

    def test_every_subject_rejects_missing_blank_boolean_and_invalid_scores_atomically(self):
        teacher=self.teacher_token(); learner=self.learner(teacher)
        row=support.mark_payload(learner)
        for subject in SUBJECTS:
            for bad in ('', ' ', None, True, False, -0.01, 100.01):
                with self.subTest(subject=subject,value=bad):
                    response=self.submit(teacher,[{**row,subject:bad}])
                    self.assertEqual(response.status_code,422,response.text)
            missing={k:v for k,v in row.items() if k!=subject}
            self.assertEqual(self.submit(teacher,[missing]).status_code,422)
        with self.Session() as db:
            self.assertEqual(db.query(Marks).count(),0); self.assertEqual(db.query(RequestReceipt).filter_by(operation='marks:submit').count(),0)
        zero=self.submit(teacher,[{**row,**dict.fromkeys(SUBJECTS,0)}])
        self.assertEqual(zero.status_code,200,zero.text)
        self.assertEqual(zero.json()['results'][0]['total'],0)

    def test_invalid_context_and_expected_status_codes(self):
        teacher=self.teacher_token(); admin=self.admin_token(); learner=self.learner(teacher)
        for changes in ({'academic_year':1999},{'academic_year':2201},{'term':4},{'class_name':' '},{'learner_id':'bad-id'}):
            self.assertEqual(self.submit(teacher,[{**support.mark_payload(learner),**changes}]).status_code,422)
        unknown=str(uuid4())
        for path in (f'/learners/{unknown}',f'/reports/learner/{unknown}?academic_year=2026&term=3','/fees/records/999999/payments','/fees/records/999999/statement.pdf'):
            self.assertEqual(self.client.get(path,headers=support.headers(admin)).status_code,404,path)
        for path in ('/marks','/learners','/fees','/reports/dashboard','/admin/dashboard'):
            self.assertEqual(self.client.get(path).status_code,401,path)
        self.assertEqual(self.client.get('/fees',headers=support.headers(teacher)).status_code,403)
        self.assertEqual(self.submit(admin,[support.mark_payload(learner)]).status_code,403)
        self.assertEqual(self.client.post('/marks/submit',headers=support.headers(teacher),content='{bad json',).status_code,422)
        self.assertEqual(self.client.get('/marks?academic_year=2026&term=0',headers=support.headers(teacher)).status_code,422)

    def test_all_payment_categories_balances_decimal_credit_and_charge_edits(self):
        admin=self.admin_token(); learner=self.learner(admin)
        charges={'pta_required':100,'remedials_required':200,'welfare_required':300,'lunch_required':400,'school_required':1000}
        body={'learner_id':learner,'grade':'7','academic_year':2026,'term':3,**charges}
        fee=self.client.post('/fees',headers=support.headers(admin),json=body).json()
        for category,amount in [('pta',25.5),('remedials',50.25),('welfare',75.75),('lunch',100.5),('school',125.25)]:
            response=self.client.post(f"/fees/records/{fee['id']}/payments",headers=support.headers(admin),json={'category':category,'amount':amount,'payment_date':'2026-10-26','reference':f'{category}-receipt'})
            self.assertEqual(response.status_code,200,response.text)
        fee=self.client.get('/fees?academic_year=2026&term=3',headers=support.headers(admin)).json()[0]
        self.assertAlmostEqual(fee['total_required'],2000); self.assertAlmostEqual(fee['total_paid'],377.25); self.assertAlmostEqual(fee['total_balance'],1622.75)
        self.assertEqual([fee[f'{c}_fee'] for c in ('pta','remedials','welfare','lunch','school')],[25.5,50.25,75.75,100.5,125.25])
        # Re-saving charges must not erase the ledger or paid totals.
        updated=self.client.post('/fees',headers=support.headers(admin),json={**body,'school_required':100}).json()
        self.assertEqual(updated['id'],fee['id']); self.assertAlmostEqual(updated['total_paid'],377.25); self.assertAlmostEqual(updated['total_balance'],722.75)
        overpayment=self.client.post(f"/fees/records/{fee['id']}/payments",headers=support.headers(admin),json={'category':'school','amount':1000,'payment_date':'2026-10-26'})
        self.assertEqual(overpayment.status_code,200)
        fee=self.client.get('/fees',headers=support.headers(admin)).json()[0]
        self.assertAlmostEqual(fee['total_balance'],-277.25)
        with self.Session() as db: self.assertEqual(db.query(FeePayment).count(),6)

    def test_custom_category_amounts_and_payments_survive_removal_on_statement(self):
        admin = self.admin_token()
        teacher = self.teacher_token()
        self.assertEqual(self.client.post('/fees/categories', headers=support.headers(teacher), json={'label': 'Transport'}).status_code, 403)
        created = self.client.post('/fees/categories', headers=support.headers(admin), json={'label': 'Transport'})
        self.assertEqual(created.status_code, 200, created.text)
        code = created.json()['code']
        learner = self.learner(admin)
        body = {'learner_id': learner, 'grade': '7', 'academic_year': 2026, 'term': 3,
                'school_required': 1000, 'custom_charges': {code: 500}}
        saved = self.client.post('/fees', headers=support.headers(admin), json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        fee_id = saved.json()['id']
        payment = self.client.post(f'/fees/records/{fee_id}/payments', headers=support.headers(admin),
                                   json={'category': code, 'amount': 125, 'payment_date': '2026-10-26'})
        self.assertEqual(payment.status_code, 200, payment.text)
        removed = self.client.put(f'/fees/categories/{code}', headers=support.headers(admin), json={'active': False})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(self.client.post('/fees', headers=support.headers(admin), json={**body, 'custom_charges': {code: 600}}).status_code, 422)
        old_client_body = {field: value for field, value in body.items() if field != 'custom_charges'}
        saved = self.client.post('/fees', headers=support.headers(admin), json=old_client_body).json()
        self.assertEqual((saved['total_required'], saved['total_paid'], saved['total_balance']), (1500, 125, 1375))
        statement, _ = pdf_text(self.client.get(f'/fees/records/{fee_id}/statement.pdf', headers=support.headers(admin)))
        self.assertRegex(statement, r'Transport\s+500\.00\s+125\.00\s+375\.00')
        self.assertEqual(self.client.put(f'/fees/categories/{code}', headers=support.headers(admin), json={'active': True}).status_code, 200)

    def test_invalid_payment_category_date_or_forged_opening_flag_changes_nothing(self):
        admin=self.admin_token(); fee=self.fee(admin,self.learner(admin))
        valid={'category':'school','amount':50,'payment_date':'2026-10-26'}
        for changes in ({'category':'other'},{'payment_date':'2026-02-30'},{'amount':0},{'amount':-5},{'amount':None},{'is_opening_balance':True}):
            response=self.client.post(f"/fees/records/{fee['id']}/payments",headers=support.headers(admin),json={**valid,**changes})
            self.assertEqual(response.status_code,422,response.text)
        with self.Session() as db:
            self.assertEqual(db.query(FeePayment).count(),0); self.assertEqual(db.get(Fee,fee['id']).total_paid,0)

    def test_missing_marks_are_unavailable_but_zero_marks_are_real_results(self):
        teacher=self.teacher_token(); admin=self.admin_token(); learner=self.learner(teacher); self.fee(admin,learner)
        url='/reports/dashboard?academic_year=2026&term=3'
        body=self.client.get(url,headers=support.headers(admin)).json()
        self.assertIsNone(body['items'][0]['marks']); self.assertIsNone(body['school_summary']['average_school_score'])
        self.submit(teacher,[support.mark_payload(learner,**dict.fromkeys(SUBJECTS,0))])
        body=self.client.get(url,headers=support.headers(admin)).json()
        self.assertEqual(body['items'][0]['marks']['total'],0); self.assertEqual(body['school_summary']['average_school_score'],0)
        self.assertEqual(body['items'][0]['marks']['status'],'BE2')

    def test_pdf_contents_identify_learner_period_scores_fees_and_exclude_other_periods(self):
        teacher=self.teacher_token(); admin=self.admin_token()
        learner=self.learner(teacher,'Report Learner'); other=self.learner(teacher,'Excluded Learner')
        self.fee(admin,learner)
        self.submit(teacher,[support.mark_payload(learner,**dict.fromkeys(SUBJECTS,80)),support.mark_payload(other,term=2,**dict.fromkeys(SUBJECTS,10))])
        headers=support.headers(admin)
        text,_=pdf_text(self.client.get(f'/reports/learner/{learner}/pdf?academic_year=2026&term=3&class_name=7',headers=headers))
        for expected in ('Report Learner',learner,'2026','Term: 3','Mathematics: 80','Total: 720','Average: 80','Rank: 1','EE2','1000.00'):
            self.assertIn(expected,text)
        self.assertNotIn('Excluded Learner',text)
        text,_=pdf_text(self.client.get('/reports/dashboard?academic_year=2026&term=3&export=pdf',headers=headers))
        for expected in ('2026 Term 3','Total Learners: 1','Total Required: 1000'):
            self.assertIn(expected,text)
        self.assertNotIn('Average School Score', text)
        self.assertNotIn('Average Class Score', text)
        csv_response = self.client.get('/reports/dashboard?academic_year=2026&term=3&export=csv', headers=headers)
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn('Total Balance', csv_response.text)
        for academic_column in ('Total Marks', 'Average', 'Status', 'Rank'):
            self.assertNotIn(academic_column, csv_response.text.splitlines()[0])
        text,reader=pdf_text(self.client.get('/marks/export/pdf?academic_year=2026&term=3',headers=support.headers(teacher)))
        for expected in ('Report Learner','Mathematics','EE2','CLASS SUMMARY','720'):
            self.assertIn(expected,text)
        self.assertNotIn('Excluded Learner',text)
        # A correct text stream is insufficient if the table is drawn off the page.
        for page in reader.pages:
            def within_page(text,cm,tm,font,size):
                if text.strip():
                    x=tm[4]*cm[0]+tm[5]*cm[2]+cm[4]
                    self.assertGreaterEqual(x,-1,repr(text)); self.assertLessEqual(x,float(page.mediabox.width),repr(text))
            page.extract_text(visitor_text=within_page)

    def test_fee_statement_has_payments_and_repeats_headers_on_multiple_pages(self):
        admin=self.admin_token(); fee=self.fee(admin,self.learner(admin,'Statement Learner'))
        with self.Session() as db:
            for index in range(65):
                db.add(FeePayment(fee_id=fee['id'],category='school',amount=1,payment_date=datetime(2026,10,26).date(),reference=f'Receipt-{index:03}',is_opening_balance=False))
            db.commit()
        response=self.client.get(f"/fees/records/{fee['id']}/statement.pdf",headers=support.headers(admin))
        text,reader=pdf_text(response)
        self.assertGreater(len(reader.pages),1)
        for expected in ('Statement Learner','2026 - Term 3','School','1000.00','Receipt-000','Receipt-064','Payment history'):
            self.assertIn(expected,text)
        self.assertTrue(all('Student Fee Statement' in page.extract_text() for page in reader.pages))

class OpeningBalanceTests(unittest.TestCase):
    def test_all_opening_categories_migrate_once_without_inventing_payment_dates(self):
        engine=create_engine('sqlite://')
        try:
            meta=import_module('migrations.versions.0001_legacy_baseline').legacy_metadata(); meta.create_all(engine)
            with engine.begin() as db:
                fee_id=db.execute(meta.tables['fees'].insert().values(learner_name='Legacy Learner',grade='7',school_required=1000,pta_fee=10,remedials_fee=20,welfare_fee=30,lunch_fee=40,school_fee=50)).inserted_primary_key[0]
                db.execute(meta.tables['fee_payments'].insert().values(fee_id=fee_id,category='school',amount=50,is_opening_balance=False,created_at=datetime.now(timezone.utc)))
            init_db(engine); init_db(engine)
            with engine.connect() as db:
                rows=db.execute(select(FeePayment.__table__)).mappings().all()
                self.assertEqual(len(rows),5)
                self.assertEqual({r['category']:r['amount'] for r in rows},{'pta':10,'remedials':20,'welfare':30,'lunch':40,'school':50})
                self.assertEqual(sum(r['is_opening_balance'] for r in rows),4)
                self.assertTrue(all(r['payment_date'] is None for r in rows if r['is_opening_balance']))
        finally: engine.dispose()
