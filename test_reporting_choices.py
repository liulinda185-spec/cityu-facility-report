"""Quick issue choices and repeat-report charts, using a temporary database."""
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta

_TEMP = tempfile.TemporaryDirectory()
os.environ['FACILITY_DB_PATH'] = str(Path(_TEMP.name) / 'reporting.db')
os.environ['OFFICER_TOKEN'] = 'testtoken123'
os.environ['VISION_BACKEND'] = 'disabled'
os.environ['DATABASE_URL'] = ''

from fastapi.testclient import TestClient
from app.main import app
from app import db, reporting, ratelimit


class ReportingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        _TEMP.cleanup()

    def setUp(self):
        ratelimit.reset()
        self.client.cookies.clear()
        conn = db.get_conn()
        for table in ['report_details','status_events','tickets','user_events']:
            conn.execute('DELETE FROM '+table)
        conn.commit();conn.close()

    def submit(self, client=None, **kwargs):
        response = (client or self.client).post('/api/reports', data={
            'zone_code':'YKM-4-CONC', 'issue_kind':'lighting', **kwargs})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['code']

    def insights(self, **kwargs):
        response = self.client.get('/api/report-insights', params={'token':'testtoken123', **kwargs})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_choice_without_typing_creates_complete_report(self):
        code = self.submit()
        ticket = self.client.get('/api/reports/'+code).json()['ticket']
        self.assertEqual(ticket['description'], reporting.ISSUE_CHOICES['lighting']['description'])
        self.assertNotIn('session_id', ticket)
        conn=db.get_conn()
        row=conn.execute('SELECT * FROM report_details WHERE ticket_code=?',(code,)).fetchone()
        self.assertEqual(row['issue_kind'],'lighting')
        self.assertEqual(row['session_id'], self.client.cookies.get('fr_sid'))
        conn.close()

    def test_student_notes_are_preserved(self):
        code = self.submit(description='Second lamp beside LT1, flickers every few seconds.')
        self.assertEqual(self.client.get('/api/reports/'+code).json()['ticket']['description'],
                         'Second lamp beside LT1, flickers every few seconds.')

    def test_other_and_legacy_need_description(self):
        for kind in ['other','']:
            self.assertEqual(self.client.post('/api/reports', data={'zone_code':'YKM-4-CONC','issue_kind':kind}).status_code,400)
            self.submit(issue_kind=kind, description='The locker hinge has snapped.')

    def test_unknown_choice_is_rejected(self):
        self.assertEqual(self.client.post('/api/reports',data={
            'zone_code':'YKM-4-CONC','issue_kind':'invented','description':'Valid description'}).status_code,400)

    def test_all_choices_are_public_and_have_other(self):
        choices = self.client.get('/api/issue-choices').json()
        self.assertEqual({c['code'] for c in choices},set(reporting.ISSUE_CHOICES))
        self.assertIn('other',{c['code'] for c in choices})

    def test_one_browser_cannot_look_like_many_reporting_sessions(self):
        self.submit();self.submit()
        second = TestClient(app)
        self.submit(client=second)
        data=self.insights()
        self.assertEqual(data['total_reports'],3)
        self.assertEqual(data['groups'][0]['reports'],3)
        self.assertEqual(data['groups'][0]['reporting_sessions'],2)
        self.assertEqual(data['groups'][0]['open_reports'],3)
        self.assertEqual(sum(d['reports'] for d in data['trend']),3)
        self.assertNotIn('session_id',str(data))

    def test_client_telemetry_cannot_inflate_chart(self):
        code=self.submit();self.submit()
        second=TestClient(app)
        second.post('/api/events',json={'events':[{'event':'report_submitted','ticket_code':code,'page':'index'}]})
        data=self.insights()
        self.assertEqual(data['total_reports'],2)
        self.assertEqual(data['groups'][0]['reporting_sessions'],1)

    def test_different_assets_and_areas_do_not_become_duplicates(self):
        self.submit(asset_code='L-01');self.submit(asset_code='L-02')
        self.submit(zone_code='YKM-4-CONC-COFFEE',asset_code='L-01')
        self.assertEqual(self.insights()['repeated_groups'],0)

    def test_open_only_filter_and_urgent_count(self):
        code=self.submit(impact='SAFETY');self.submit();self.submit()
        conn=db.get_conn();conn.execute("UPDATE tickets SET status='RESOLVED' WHERE code=?",(code,));conn.commit();conn.close()
        self.assertEqual(self.insights()['groups'][0]['urgent_reports'],1)
        data=self.insights(open_only='true')
        self.assertEqual(data['total_reports'],2)
        self.assertEqual(data['groups'][0]['urgent_reports'],0)

    def test_time_window_excludes_old_reports(self):
        code=self.submit();self.submit()
        conn=db.get_conn();conn.execute('UPDATE tickets SET created_at=? WHERE code=?',
            ((datetime.now()-timedelta(days=40)).isoformat(),code));conn.commit();conn.close()
        self.assertEqual(self.insights(days=7)['repeated_groups'],0)
        self.assertEqual(self.insights(days=90)['repeated_groups'],1)

    def test_chart_and_api_require_officer_sign_in(self):
        self.assertEqual(self.client.get('/api/report-insights').status_code,403)
        self.assertEqual(self.client.get('/api/report-insights?as_html=true').status_code,403)

    def test_chart_escapes_student_text_and_has_a_table(self):
        text='<script>alert("student")</script> broken unusual object'
        self.submit(issue_kind='other',description=text)
        self.submit(issue_kind='other',description=text)
        response=self.client.get('/api/report-insights',params={'token':'testtoken123','as_html':'true'})
        self.assertEqual(response.status_code,200)
        self.assertNotIn('<script>',response.text)
        self.assertIn('&lt;script&gt;',response.text)
        self.assertIn('<caption>Reports by day</caption>',response.text)
        self.assertIn('Review related reports',response.text)

    def test_report_frequency_never_overrides_safety(self):
        codes=[self.submit() for _ in range(3)]
        for code in codes:
            self.assertEqual(self.client.get('/api/reports/'+code).json()['ticket']['priority'],'P3')

    def test_session_retention_cleanup_is_repeatable(self):
        code=self.submit()
        conn=db.get_conn();conn.execute('UPDATE tickets SET created_at=? WHERE code=?',
            ((datetime.now()-timedelta(days=181)).isoformat(),code));conn.commit();conn.close()
        reporting.init_schema();reporting.init_schema()
        conn=db.get_conn();row=conn.execute('SELECT session_id FROM report_details WHERE ticket_code=?',(code,)).fetchone();conn.close()
        self.assertIsNone(row['session_id'])


if __name__=='__main__':
    unittest.main()
