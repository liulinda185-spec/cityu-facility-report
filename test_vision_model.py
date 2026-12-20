"""Optional real MobileNet -> classifier -> reload smoke test.

VISION_RUN_MODEL_TESTS=1 TORCH_HOME=/path/to/cache python -m unittest -v test_vision_model
Downloads official weights once. Uses synthetic images, never student data;
results test the plumbing and are NOT evidence of campus damage accuracy.
"""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image


@unittest.skipUnless(os.getenv('VISION_RUN_MODEL_TESTS') == '1', 'Optional real model smoke test')
class RealModelSmokeTest(unittest.TestCase):
    def test_training_saved_encoder_reload_and_gate(self):
        from app import db
        from app.vision import model, service
        from ml.train_vision import train
        rng = np.random.default_rng(42)
        photos, rows = {}, []
        for i in range(80):
            label = 'cleaning' if i < 40 else 'no_visible_damage'
            color = np.array([175, 45, 45] if i < 40 else [45, 45, 175])
            array = np.clip(color + rng.integers(-35, 36, (32, 32, 3)), 0, 255).astype('uint8')
            out = io.BytesIO()
            Image.fromarray(array).resize((128,128)).save(out, format='PNG')
            key = f'synthetic-{i}'
            photos[key] = out.getvalue()
            rows.append({'ticket_code':key,'photo_path':key,'reviewed_label':label,'incident_group':key})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            with patch.object(db, 'DB_PATH', path / 'smoke.db'), patch.object(db, 'USE_POSTGRES', False):
                db.init_db()
                with patch.object(service, 'training_rows', return_value=rows), patch('app.storage.read', side_effect=photos.__getitem__):
                    meta = train(path / 'candidate')
            self.assertEqual(meta['unique_photos'], 80)
            self.assertFalse(set(meta['split']['train_hashes']) & set(meta['split']['holdout_hashes']))
            self.assertTrue((path / 'candidate' / 'encoder.pt').exists())
            self.assertTrue((path / 'candidate' / 'classifier.joblib').exists())
            self.assertEqual(meta['evaluation_passed'], meta['macro_f1'] >= .75 and meta['minimum_class_recall'] >= .5)
            model._cached = None
            try:
                with patch.dict(os.environ, {'VISION_MODEL_DIR':str(path / 'candidate')}), patch(
                        'torchvision.models._api.load_state_dict_from_url', side_effect=AssertionError('Inference must not download weights')):
                    if meta['evaluation_passed']:
                        result, version = model.predict(photos['synthetic-1'])
                        self.assertIn(result['label'], service.LABELS)
                        self.assertEqual(version, meta['version'])
                    else:
                        self.assertRaises(ValueError, model.predict, photos['synthetic-1'])
                # Refuse failed candidates regardless of the serialized estimator.
                meta['evaluation_passed'] = False
                (path / 'candidate' / 'metrics.json').write_text(json.dumps(meta))
                model._cached = None
                with patch.dict(os.environ, {'VISION_MODEL_DIR':str(path / 'candidate')}):
                    self.assertRaises(ValueError, model.predict, photos['synthetic-1'])
            finally:
                model._cached = None


if __name__ == '__main__':
    unittest.main()
