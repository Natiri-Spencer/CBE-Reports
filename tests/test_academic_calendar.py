from copy import deepcopy
from datetime import date
import unittest
from tests import test_api as support
from app.utils.academic_calendar import current_academic_period
from app.models.academic_calendar import AcademicCalendarYear
from app.models.admin_activity import AdminActivity


def calendar_body(year=2027, revision=0):
    return {"revision": revision, "terms": [
        {"term": term, "start_date": f"{year}-{start}", "end_date": f"{year}-{end}",
         "instruction_weeks": weeks, "holiday_after_weeks": 3, "holiday_after": f"After Term {term}"}
        for term, start, end, weeks in [(1, "01-11", "04-09", 12), (2, "05-03", "08-06", 13), (3, "09-06", "11-12", 10)]]}


class AcademicCalendarTests(unittest.TestCase):
    setUpClass = support.ApiTests.__dict__["setUpClass"]
    tearDownClass = support.ApiTests.__dict__["tearDownClass"]
    setUp = support.ApiTests.setUp
    admin_token = support.ApiTests.admin_token
    teacher_token = support.ApiTests.teacher_token

    def save(self, token, body, year=2027, key=None):
        return self.client.put(f"/fees/calendar/{year}", headers=support.headers(token, key), json=body)

    def test_years_are_independent_and_edits_survive_new_sessions(self):
        token = self.admin_token()
        default = self.client.get('/fees/calendar?academic_year=2027', headers=support.headers(token)).json()
        self.assertFalse(default['is_saved']); self.assertEqual(default['revision'], 0)
        saved = self.save(token, calendar_body())
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['revision'], 1)
        edited = calendar_body(revision=1); edited['terms'][0]['instruction_weeks'] = 11
        self.assertEqual(self.save(token, edited).status_code, 200)
        self.assertEqual(self.save(token, calendar_body(2028), 2028).status_code, 200)
        first = self.client.get('/fees/calendar?academic_year=2027', headers=support.headers(token)).json()
        other = self.client.get('/fees/calendar?academic_year=2028', headers=support.headers(token)).json()
        self.assertEqual(first['terms'][0]['instruction_weeks'], 11)
        self.assertEqual(other['terms'][0]['instruction_weeks'], 12)
        with self.Session() as db:
            self.assertEqual(db.get(AcademicCalendarYear, 2027).revision, 2)
            self.assertEqual(db.query(AdminActivity).filter_by(action='academic_calendar_saved').count(), 3)

    def test_retries_and_stale_edits_do_not_overwrite_newer_calendar(self):
        token = self.admin_token(); body = calendar_body()
        first = self.save(token, body, key='calendar-create')
        newer = calendar_body(revision=1); newer['terms'][0]['holiday_after_weeks'] = 4
        self.assertEqual(self.save(token, newer).status_code, 200)
        replay = self.save(token, body, key='calendar-create')
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(self.save(token, newer).status_code, 409)
        current = self.client.get('/fees/calendar?academic_year=2027', headers=support.headers(token)).json()
        self.assertEqual(current['terms'][0]['holiday_after_weeks'], 4)
        self.assertEqual(current['revision'], 2)

    def test_invalid_dates_weeks_terms_and_year_are_rejected_atomically(self):
        token = self.admin_token()
        invalid = []
        for field, value in [('start_date', '2028-01-11'), ('end_date', '2027-01-01'),
                             ('instruction_weeks', 21), ('instruction_weeks', True),
                             ('holiday_after_weeks', -1), ('holiday_after', '   '), ('start_date', 'not-a-date')]:
            body = calendar_body(); body['terms'][0][field] = value; invalid.append(body)
        body = calendar_body(); body['terms'][1]['start_date'] = '2027-04-01'; invalid.append(body)
        body = calendar_body(); body['terms'][1]['term'] = 1; invalid.append(body)
        body = calendar_body(); body['terms'].pop(); invalid.append(body)
        for body in invalid:
            with self.subTest(body=body): self.assertEqual(self.save(token, body).status_code, 422)
        self.assertEqual(self.save(token, calendar_body(1999), 1999).status_code, 422)
        self.assertEqual(self.client.get('/fees/calendar?academic_year=0', headers=support.headers(token)).status_code, 422)
        with self.Session() as db: self.assertEqual(db.query(AcademicCalendarYear).count(), 0)

    def test_only_administrators_can_read_and_change_calendars(self):
        self.assertEqual(self.client.get('/fees/calendar').status_code, 401)
        self.assertEqual(self.client.put('/fees/calendar/2027', json=calendar_body()).status_code, 401)
        teacher = self.teacher_token()
        self.assertEqual(self.client.get('/fees/calendar', headers=support.headers(teacher)).status_code, 403)
        self.assertEqual(self.save(teacher, calendar_body()).status_code, 403)

    def test_school_and_holiday_weeks_can_be_edited_independently_of_dates(self):
        token = self.admin_token()
        body = calendar_body()
        body['terms'][0].update(start_date='2027-01-04', end_date='2027-04-02', instruction_weeks=14, holiday_after_weeks=5)
        saved = self.save(token, body)
        self.assertEqual(saved.status_code, 200, saved.text)
        body['revision'] = 1
        body['terms'][0].update(instruction_weeks=15, holiday_after_weeks=4)
        self.assertEqual(self.save(token, body).status_code, 200)
        loaded = self.client.get('/fees/calendar?academic_year=2027', headers=support.headers(token)).json()['terms'][0]
        self.assertEqual((loaded['instruction_weeks'], loaded['holiday_after_weeks']), (15, 4))
        self.assertEqual((loaded['start_date'], loaded['end_date']), ('2027-01-04', '2027-04-02'))

    def test_saved_dates_determine_current_term_and_report_schedule(self):
        token = self.admin_token(); self.assertEqual(self.save(token, calendar_body()).status_code, 200)
        with self.Session() as db:
            for day, expected in [('01-01', 1), ('04-20', 1), ('05-03', 2), ('08-20', 2), ('09-06', 3), ('12-20', 3)]:
                self.assertEqual(current_academic_period(date.fromisoformat('2027-' + day), db=db), (2027, expected))
        report = self.client.get('/reports/dashboard?academic_year=2027&term=1', headers=support.headers(token))
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual(report.json()['term_schedule']['start_date'], '2027-01-11')
        self.assertEqual(report.json()['term_schedule']['instruction_weeks'], 12)
