"""Photo review, consent, background failure, storage and split regressions.

Run: python -m unittest -v test_photo_vision
Uses a temporary database and temporary uploads; never calls a vision server.
"""
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_TEMP = tempfile.TemporaryDirectory()
os.environ['FACILITY_DB_PATH'] = str(Path(_TEMP.name) / 'vision-test.db')
os.environ['OFFICER_TOKEN'] = 'vision-test-token'
os.environ['VISION_BACKEND'] = 'disabled'
os.environ['DATABASE_URL'] = ''

from PIL import Image
from fastapi.testclient import TestClient
from app import db, storage, ratelimit
from app.main import app
from app.vision import service
from ml.train_vision import fingerprints, prepare_examples, split_examples
import numpy as np


def photo_bytes(color='red', metadata=None):
    output = io.BytesIO()
    Image.new('RGB', (64, 64), color).save(output, format='PNG', pnginfo=metadata)
    return output.getvalue()


class PhotoVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uploads = Path(_TEMP.name) / 'uploads'
        cls.uploads.mkdir()
        cls.patch = patch.object(storage, 'UPLOAD_DIR', cls.uploads)
        cls.patch.start()
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.patch.stop()
        _TEMP.cleanup()

    def setUp(self):
        ratelimit.reset()

    def submit(self, consent=False, data=None):
        response = self.client.post('/api/reports', data={
            'zone_code': 'YKM-4-CONC', 'description': 'A damaged chair by the coffee cart',
            'photo_training_consent': str(consent).lower(),
        }, files={'photo': ('photo.png', data or photo_bytes(), 'image/png')})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['code']

    def assessment(self, code):
        return self.client.get(f'/api/queue/{code}/photo-assessment',
                               params={'token': 'vision-test-token'}).json()

    def review(self, code, **kwargs):
        return self.client.post(f'/api/queue/{code}/photo-review', data={
            'token': 'vision-test-token', 'label': 'broken_fixture', **kwargs})

    def test_no_consent_cannot_train(self):
        code = self.submit()
        self.assertEqual(self.assessment(code)['training_consent'], 0)
        result = self.review(code, approve_training='true', incident_group='chair-1')
        self.assertEqual(result.status_code, 400)
        self.assertNotIn(code, [r['ticket_code'] for r in service.training_rows()])

    def test_consent_alone_does_not_create_training_label(self):
        code = self.submit(True)
        self.assertNotIn(code, [r['ticket_code'] for r in service.training_rows()])
        self.assertEqual(self.review(code).status_code, 200)
        self.assertNotIn(code, [r['ticket_code'] for r in service.training_rows()])
        self.assertEqual(self.review(code, approve_training='true', incident_group='chair-2').status_code, 200)
        self.assertIn(code, [r['ticket_code'] for r in service.training_rows()])
        # Unchecking approval removes it from future training snapshots.
        self.assertEqual(self.review(code, approve_training='false').status_code, 200)
        self.assertNotIn(code, [r['ticket_code'] for r in service.training_rows()])

    def test_training_requires_confirmed_label_and_incident(self):
        code = self.submit(True)
        self.assertEqual(self.review(code, approve_training='true').status_code, 400)
        self.assertEqual(self.review(code, label='unclear', approve_training='true', incident_group='x').status_code, 400)
        self.assertEqual(self.review(code, label='made-up').status_code, 400)

    def test_endpoints_are_officer_only(self):
        code = self.submit(True)
        for path in ['/api/vision/readiness', f'/api/queue/{code}/photo-assessment']:
            self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.post(f'/api/queue/{code}/photo-review', data={'label':'crack'}).status_code, 403)
        self.assertEqual(self.client.post(f'/api/queue/{code}/photo-assessment').status_code, 403)
        self.assertEqual(self.client.get('/api/vision/config').json(), {'enabled': False})

    def test_prediction_is_not_a_training_label_or_public_payload(self):
        prediction = {'label':'crack', 'confidence':.8, 'summary':'Visible surface crack'}
        with patch.dict(os.environ, {'VISION_BACKEND':'ollama'}), patch.object(service, 'assess', return_value=(prediction, 'test-model')):
            code = self.submit(True)
        row = self.assessment(code)
        self.assertEqual(row['state'], 'ready')
        self.assertEqual(row['prediction']['label'], 'crack')
        self.assertIsNone(row['reviewed_label'])
        self.assertEqual(row['training_approved'], 0)
        public = self.client.get('/api/reports/' + code).json()['ticket']
        for key in ['prediction','photo_path','training_consent','reviewed_label']:
            self.assertNotIn(key, public)
        self.assertEqual(public['priority'], 'P3')

    def test_ai_failure_does_not_break_report_and_can_retry(self):
        with patch.dict(os.environ, {'VISION_BACKEND':'ollama'}), patch.object(service, 'assess', side_effect=TimeoutError):
            code = self.submit()
            self.assertEqual(self.assessment(code)['state'], 'failed')
        with patch.dict(os.environ, {'VISION_BACKEND':'ollama'}), patch.object(service, 'assess', return_value=(
            {'label':'unclear','confidence':.2,'summary':'Blurred image'}, 'retry-model')):
            r = self.client.post(f'/api/queue/{code}/photo-assessment', data={'token':'vision-test-token'})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.assessment(code)['state'], 'ready')

    def test_stale_background_job_can_be_recovered(self):
        code = self.submit()
        conn = db.get_conn()
        conn.execute("UPDATE photo_assessments SET state='processing', updated_at='2000-01-01T00:00:00+00:00' WHERE ticket_code=?", (code,))
        conn.commit(); conn.close()
        with patch.dict(os.environ, {'VISION_BACKEND':'ollama'}), patch.object(service, 'assess', return_value=(
            {'label':'cleaning','confidence':.8,'summary':'Spill'}, 'recovered')):
            self.client.post(f'/api/queue/{code}/photo-assessment', data={'token':'vision-test-token'})
        self.assertEqual(self.assessment(code)['state'], 'ready')

    def test_image_decoder_and_storage_are_bounded(self):
        self.assertRaises(ValueError, service.image_from_bytes, b'not an image')
        self.assertRaises(ValueError, service.image_from_bytes, b'x' * (service.MAX_BYTES + 1))
        self.assertRaises(ValueError, storage.read, '../app/main.py')
        self.assertRaises(ValueError, storage.read, 'https://example.com/image.png')
        image = Image.open(io.BytesIO(service.clean_image_bytes(photo_bytes())))
        self.assertEqual(image.format, 'JPEG')
        self.assertFalse(image.getexif())

    def test_output_validation(self):
        for value in [None, [], {'label':'fake','confidence':.9},
                      {'label':'crack','confidence':float('nan')},
                      {'label':'crack','confidence':2}, {'label':'crack','confidence':True}]:
            self.assertRaises(ValueError, service.validate_prediction, value)

    def test_not_enough_data_refuses_training(self):
        self.assertRaises(ValueError, split_examples, np.array(['crack'] * 30), np.arange(30))
        self.assertRaises(ValueError, split_examples, np.array(['crack'] * 20 + ['cleaning'] * 20), np.array([0]*20+[1]*20))

    def test_holdout_groups_never_overlap(self):
        labels = np.array(['crack'] * 40 + ['cleaning'] * 40)
        groups = np.repeat(np.arange(40), 2)
        train, test = split_examples(labels, groups)
        self.assertFalse(set(groups[train]) & set(groups[test]))
        self.assertEqual(set(labels[train]), set(labels[test]))

    def test_duplicate_images_are_not_independent_examples(self):
        data = photo_bytes()
        rows = [{'ticket_code':'a','reviewed_label':'crack','incident_group':'one','photo_path':'a'},
                {'ticket_code':'b','reviewed_label':'crack','incident_group':'two','photo_path':'b'}]
        with patch.object(storage, 'read', return_value=data):
            examples, groups = prepare_examples(rows)
            self.assertEqual(len(examples), 1)
            rows[1]['reviewed_label'] = 'cleaning'
            self.assertRaises(ValueError, prepare_examples, rows)

    def test_ollama_remote_endpoint_is_refused(self):
        with patch.dict(os.environ, {'VISION_BACKEND':'ollama','VISION_OLLAMA_URL':'https://external.example'}):
            self.assertRaises(ValueError, service.assess, photo_bytes())

    def test_init_is_repeatable(self):
        service.init_schema()
        service.init_schema()


if __name__ == '__main__':
    unittest.main()
