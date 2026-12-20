import unittest
from tests import test_api as support


class GradeFeeTests(unittest.TestCase):
    setUpClass = support.ApiTests.__dict__["setUpClass"]
    tearDownClass = support.ApiTests.__dict__["tearDownClass"]
    setUp = support.ApiTests.setUp
    admin_token = support.ApiTests.admin_token
    teacher_token = support.ApiTests.teacher_token
    learner = support.ApiTests.learner

    def test_grade_filter_separates_aliases_grades_and_periods(self):
        token = self.admin_token()
        for index, (grade, year, term) in enumerate([('7', 2026, 3), (' Grade 7 ', 2026, 3), ('grade8', 2026, 3), ('Grade 9', 2026, 3), ('17', 2026, 3), ('7', 2027, 1)]):
            learner = self.learner(token, f'Grade Test {index}', grade)
            response = self.client.post('/fees', headers=support.headers(token), json={
                'learner_id': learner, 'grade': grade, 'academic_year': year, 'term': term, 'school_required': (index + 1) * 100})
            self.assertEqual(response.status_code, 200, response.text)
        for grade, expected in [('7', [100, 200]), ('8', [300]), ('9', [400])]:
            response = self.client.get(f'/fees?grade={grade}&academic_year=2026&term=3', headers=support.headers(token))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(sorted(item['total_required'] for item in response.json()), expected)
        self.assertEqual(len(self.client.get('/fees?grade=7', headers=support.headers(token)).json()), 3)
        self.assertEqual(len(self.client.get('/fees', headers=support.headers(token)).json()), 6)
        for grade, count in [('7', 3), ('8', 1), ('9', 1)]:
            roster = self.client.get(f'/learners?grade={grade}&limit=10', headers=support.headers(token))
            self.assertEqual(roster.status_code, 200, roster.text)
            self.assertEqual(roster.json()['total'], count)
        self.assertEqual(self.client.get('/learners?grade=10', headers=support.headers(token)).status_code, 422)

    def test_grade_filter_retains_admin_permissions_and_rejects_unknown_grades(self):
        self.assertEqual(self.client.get('/fees?grade=7').status_code, 401)
        teacher = self.teacher_token()
        self.assertEqual(self.client.get('/fees?grade=7', headers=support.headers(teacher)).status_code, 403)
        admin = self.admin_token()
        self.assertEqual(self.client.get('/fees?grade=10', headers=support.headers(admin)).status_code, 422)

    def test_bulk_term_fee_creates_missing_records_and_keeps_payments_and_other_grades(self):
        admin = self.admin_token()
        existing = self.learner(admin, 'Existing', '7')
        added = self.learner(admin, 'New', 'Grade 7')
        other = self.learner(admin, 'Other', '8')
        for learner, grade, term in [(existing, '7', 3), (existing, '7', 2), (other, '8', 3)]:
            response = self.client.post('/fees', headers=support.headers(admin), json={
                'learner_id': learner, 'grade': grade, 'academic_year': 2026, 'term': term,
                'pta_required': 200, 'school_required': 800})
            self.assertEqual(response.status_code, 200, response.text)
            if grade == '7' and term == 3:
                fee_id = response.json()['id']
        paid = self.client.post(f'/fees/records/{fee_id}/payments', headers=support.headers(admin), json={
            'category': 'school', 'amount': 100, 'payment_date': '2026-11-09'})
        self.assertEqual(paid.status_code, 200, paid.text)
        body = {'grade': '7', 'academic_year': 2026, 'term': 3, 'total_cents': 150000}
        headers = support.headers(admin)
        applied = self.client.post('/fees/grade-term', headers=headers, json=body)
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(self.client.post('/fees/grade-term', headers=headers, json=body).json(), applied.json())
        updated = {row['learner_id']: row for row in applied.json()}
        self.assertEqual(set(updated), {existing, added})
        self.assertEqual((updated[existing]['pta_required'], updated[existing]['total_paid'], updated[existing]['total_balance']), (200, 100, 1400))
        self.assertEqual(updated[added]['total_balance'], 1500)
        failed = self.client.post('/fees/grade-term', headers=support.headers(admin), json={**body, 'total_cents': 10000})
        self.assertEqual(failed.status_code, 422)
        records = self.client.get('/fees', headers=support.headers(admin)).json()
        self.assertEqual(sorted(row['total_required'] for row in records), [1000, 1000, 1500, 1500])
