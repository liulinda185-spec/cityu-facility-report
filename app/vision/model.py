"""Frozen MobileNetV3 image embeddings + a reviewed-label classifier.

PyTorch and torchvision are optional; ordinary reporting never imports them.
Only load trusted, operator-built model directories (joblib uses pickle).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading

from .service import image_from_bytes, validate_prediction

EXTRACTOR = "mobilenet_v3_small:IMAGENET1K_V1"
_cached = None
_lock = threading.Lock()


class ImageEncoder:
    def __init__(self, state_path=None):
        import torch
        from torchvision.models import mobilenet_v3_small, MobileNet_V3_Small_Weights
        self.torch = torch
        torch.set_num_threads(1)
        weights = MobileNet_V3_Small_Weights.IMAGENET1K_V1
        self.transform = weights.transforms()
        self.model = mobilenet_v3_small(weights=None if state_path else weights)
        if state_path:
            self.model.load_state_dict(torch.load(state_path, map_location="cpu", weights_only=True))
        self.model.eval()

    def encode(self, data):
        tensor = self.transform(image_from_bytes(data)).unsqueeze(0)
        with self.torch.inference_mode():
            value = self.model.avgpool(self.model.features(tensor)).flatten(1)
        return value.numpy()[0]

    def save(self, path):
        self.torch.save(self.model.state_dict(), path)


def predict(data):
    global _cached
    path = Path(os.environ.get("VISION_MODEL_DIR", "ml/vision-active")).resolve()
    with _lock:
        if _cached is None or _cached[0] != path:
            import joblib
            meta = json.loads((path / "metrics.json").read_text())
            if not meta.get("evaluation_passed") or meta.get("extractor") != EXTRACTOR:
                raise ValueError("Image model has not passed evaluation")
            _cached = (path, ImageEncoder(path / "encoder.pt"),
                       joblib.load(path / "classifier.joblib"), meta)
        _, encoder, classifier, meta = _cached
        scores = classifier.predict_proba([encoder.encode(data)])[0]
        index = int(scores.argmax())
        label = str(classifier.classes_[index])
        confidence = float(scores[index])
        if confidence < 0.65:
            label = "unclear"
        return validate_prediction({"label": label, "confidence": confidence,
            "summary": "Local image classifier suggestion; an officer must verify the photo."}), meta["version"]
