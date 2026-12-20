"""Train a candidate image classifier using consented, officer-approved photos.

Run: python -m ml.train_vision --output ml/vision-candidate-20261220
No automatic promotion. See VISION.md for evaluation and deployment.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import joblib
import numpy as np
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, f1_score, recall_score
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from app import storage
from app.vision import service
from app.vision.model import ImageEncoder, EXTRACTOR


def fingerprints(data):
    image = service.image_from_bytes(data)
    # Normalized pixels catch metadata-only changes; dHash groups near copies.
    exact = hashlib.sha256(image.tobytes() + str(image.size).encode()).hexdigest()
    pixels = np.asarray(image.convert("L").resize((9, 8), Image.Resampling.LANCZOS))
    bits = (pixels[:, 1:] > pixels[:, :-1]).flatten()
    perceptual = sum(int(value) << i for i, value in enumerate(bits))
    return exact, perceptual


def prepare_examples(rows):
    """Remove exact duplicates, union near copies and officer incident groups."""
    examples, seen = [], {}
    for row in rows:
        if row["reviewed_label"] not in service.LABELS or row["reviewed_label"] == "unclear":
            continue
        if not row.get("incident_group"):
            raise ValueError("Every approved photo needs an incident group")
        data = storage.read(row["photo_path"])
        exact, perceptual = fingerprints(data)
        if exact in seen:
            if seen[exact] != row["reviewed_label"]:
                raise ValueError("Identical photos have conflicting labels; review them first")
            continue
        seen[exact] = row["reviewed_label"]
        examples.append({**row, "data": data, "digest": exact, "hash": perceptual})
    parents = list(range(len(examples)))

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for i, left in enumerate(examples):
        for j in range(i):
            right = examples[j]
            if (left["incident_group"] == right["incident_group"] or
                    (left["hash"] ^ right["hash"]).bit_count() <= 4):
                parents[root(i)] = root(j)
    return examples, np.array([root(i) for i in range(len(examples))])


def split_examples(labels, groups, minimum=service.MIN_PER_CLASS):
    counts = Counter(labels)
    if len(counts) < 2 or min(counts.values()) < minimum:
        raise ValueError(f"Need at least two classes and {minimum} unique approved photos per class: {dict(counts)}")
    # Require at least five independent incident/near-copy clusters per class.
    for label in counts:
        if len(set(groups[np.asarray(labels) == label])) < 5:
            raise ValueError(f"Need at least five independent incident groups for {label}")
    labels = np.asarray(labels)
    for train, test in GroupShuffleSplit(n_splits=100, test_size=.25, random_state=42).split(labels, labels, groups):
        training_counts, test_counts = Counter(labels[train]), Counter(labels[test])
        if (set(training_counts) == set(counts) == set(test_counts)
                and min(training_counts.values()) >= 10 and min(test_counts.values()) >= 5):
            return train, test
    raise ValueError("Cannot form a representative independent holdout; collect more independent incidents")


def train(output):
    if output.exists():
        raise ValueError("Use a new output directory; existing models are never overwritten")
    service.init_schema()
    examples, groups = prepare_examples(service.training_rows())
    labels = np.array([x["reviewed_label"] for x in examples])
    train_index, test_index = split_examples(labels, groups)
    # Bootstrap data alone is insufficient: only initialize/download pretrained
    # weights after the dataset has passed the readiness checks.
    encoder = ImageEncoder()
    features = np.array([encoder.encode(x["data"]) for x in examples])
    classifier = make_pipeline(StandardScaler(), LogisticRegression(
        max_iter=2000, class_weight="balanced", random_state=42))
    classifier.fit(features[train_index], labels[train_index])
    predictions = classifier.predict(features[test_index])
    names = sorted(set(labels))
    macro_f1 = float(f1_score(labels[test_index], predictions, average="macro"))
    recall = recall_score(labels[test_index], predictions, labels=names, average=None, zero_division=0)
    version = "campus-photo-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    metrics = {"version": version, "extractor": EXTRACTOR, "classes": names,
        "unique_photos": len(examples), "class_counts": dict(Counter(labels)),
        "train_count": len(train_index), "holdout_count": len(test_index),
        "macro_f1": macro_f1, "minimum_class_recall": float(min(recall)),
        "evaluation_passed": bool(macro_f1 >= .75 and min(recall) >= .5),
        "report": classification_report(labels[test_index], predictions, output_dict=True, zero_division=0),
        "confidence_calibrated": False,
        "limitations": "Pilot gate only. No bounding boxes or safety certification. Near-copy filtering is heuristic. Validate on a later campus test set before operational reliance.",
        "split": {"train_hashes": [examples[i]["digest"] for i in train_index],
                  "holdout_hashes": [examples[i]["digest"] for i in test_index]}}
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="vision-build-", dir=output.parent))
    try:
        joblib.dump(classifier, temporary / "classifier.joblib")
        encoder.save(temporary / "encoder.pt")
        (temporary / "metrics.json").write_text(json.dumps(metrics, indent=2))
        temporary.rename(output)
    except Exception:
        shutil.rmtree(temporary)
        raise
    print(json.dumps({k: v for k, v in metrics.items() if k not in {"report", "split"}}, indent=2))
    print(f"Candidate saved to {output}. It has NOT been activated.")
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = train(args.output)
    except (ValueError, FileNotFoundError) as exc:
        parser.exit(2, f"Training stopped: {exc}\n")
    if not result["evaluation_passed"]:
        parser.exit(1, "Candidate did not pass the pilot evaluation gate; do not activate it.\n")
