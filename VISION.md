# Photo damage recognition and training

This adds image **classification**, not bounding-box object detection. Officers
can record cracks, water/damp areas, broken fixtures, visible electrical damage,
cleaning issues, no visible damage, or an unclear image. It cannot diagnose
hidden faults, certify structural safety, or replace inspection. Existing text
routing, priority, and status stay under the original report/officer workflow.

## What is available immediately

1. Students attach a photo and can optionally consent to future model training.
   Reporting works without that consent.
2. In `/officer`, choose **Review photo / label damage** on a photo report.
3. An officer checks the image, selects the confirmed label, and, where consent
   exists, can approve a privacy-checked image for training. AI suggestions are
   never copied into ground truth automatically.
4. Use the **same incident group** for multiple photos of the same fault across
   student reports. For example, `coffee-ceiling-leak-2026-12`.
5. The training progress panel counts approved photos by damage type. Old photos
   default to **no training consent** and are excluded.

`VISION_BACKEND=disabled` is the default: data collection and manual review work,
but there is no pretend AI prediction. The current text chat model configured
in `render.yaml` is not assumed to support images.

## Option A: initial suggestions from a local vision model

On a sufficiently powerful machine, install Ollama from its official source,
then download a vision-capable model (several GB):

```bash
ollama pull llama3.2-vision
export VISION_BACKEND=ollama
export VISION_OLLAMA_MODEL=llama3.2-vision
# Optional; only localhost HTTP endpoints are accepted.
export VISION_OLLAMA_URL=http://127.0.0.1:11434
uvicorn app.main:app --port 8000
```

No photo is sent to OpenAI, DeepSeek or another external vision API. Images sent
to the local model are decoded, resized, oriented and stripped of metadata;
this does not automatically anonymize visible faces. The original uploaded
photo remains in the app's existing storage. Only approve training photos without
people or personal information. Local model calls time out after 60 seconds;
reports are saved before analysis, and failures can be retried in the review
panel. The background task is best effort, not a durable worker queue. After a
server restart, officers can retry a pending/processing job older than five
minutes. Busy workers mark the assessment for retry instead of blocking reports.

The default Render free instance is unsuitable for Ollama or PyTorch training.
Do not point the localhost backend at a third-party service to bypass this.
Use a suitably provisioned server, or collect reviewed photos first and train
separately.

## Option B: train the campus image classifier

On a separate training machine with Python 3.12 and access to the same database
and stored photos (local uploads or configured R2):

```bash
pip install -r requirements.txt -r requirements-vision.txt
python -m ml.train_vision --output ml/vision-candidate-20261220
```

The first valid training run downloads official pretrained MobileNetV3-small
ImageNet weights via torchvision. Student photos are processed locally; only
model weights are downloaded. A frozen visual encoder extracts image features,
and a balanced logistic regression classifier learns the **officer labels**.
This is transfer learning, not training a large vision model from scratch.

The script refuses to train unless there are:

- At least two damage types, with 20 unique, consented, approved photos each.
  This is a bootstrap threshold, not a promise of accuracy; aim for 50–100+
  varied, independent photos per type and different lighting/angles.
- At least five independent incident/near-copy groups per class.
- A holdout split with every class represented by at least five test images and
  ten training images, without shared incident/near-copy groups.

Pixel-identical photos are deduplicated. Conflicting labels on identical images
stop training. Near copies are grouped using perceptual hashes, together with
manual incident groups. The heuristic can miss duplicates, so officer grouping
and dataset review remain necessary. A group-aware 25% holdout is evaluated
without fitting preprocessing or the classifier on its images. Do not repeatedly
tune against this same holdout; reserve later campus incidents for a final test.

A candidate passes the **pilot** gate at macro F1 >= 0.75 and minimum class recall
>= 0.50. These are starting thresholds, not safety validation. The script writes
`metrics.json`, `classifier.joblib`, and `encoder.pt` to a new directory and never
overwrites or activates an existing model. A failing candidate exits nonzero.
Inspect per-class recall, confusion/failure cases and a later independent test
set before deciding whether a model is useful. No campus accuracy is claimed
until real labeled data has been evaluated.

To activate an evaluated candidate on a machine with optional vision packages:

```bash
export VISION_BACKEND=local
export VISION_MODEL_DIR=/absolute/path/to/ml/vision-candidate-20261220
uvicorn app.main:app --port 8000
```

Load only your own trusted artifacts: joblib files can execute code. Inference
loads the saved encoder weights and does not download weights. Models that did
not pass the gate are refused. Scores below 0.65 return `unclear`; model scores
are not calibrated probabilities. All predictions still require officer review.
Restart when activating a new model version. Keep the previous version for
rollback; no automatic model promotion runs on upload or deploy.

## Privacy, persistence and operations

- Review, retry and readiness APIs require officer authentication. Public tracking
  never includes the photo, training consent, review label or AI assessment.
- Only consented **and** officer-approved rows are selected for training. Clearing
  approval excludes the image from future training snapshots. For consent
  withdrawal, have an officer clear approval; already trained artifacts require
  rebuilding/replacing the model. There is no anonymous self-service withdrawal
  endpoint because reports have no authenticated owner.
- Use Postgres and persistent R2 for deployed data. Do not commit photos,
  datasets, credentials or model artifacts to GitHub. The candidate directories
  are gitignored. Back up the photo assessment table with the application DB.
- The existing `/uploads` route and public R2 bucket settings are unchanged;
  this feature does not turn the existing photo store into private storage.
- Do not run the training command on the web server. For high traffic, replace
  best-effort background tasks with a durable, bounded queue and separate workers.
- Training is an operator-run command. Progress counts do not automatically start
  expensive training, and a newly trained model is never deployed automatically.

## Checks

```bash
python -m unittest -v test_photo_vision
```

The regression suite uses temporary storage and stubbed vision responses. It
checks consent, authentication, retry/recovery, review-only training, payload
privacy, image bounds, duplicate handling and leakage-free splitting.

An optional real-model smoke test verifies pretrained extraction, training,
artifact reload without a download, and rejection of a failed candidate:

```bash
VISION_RUN_MODEL_TESTS=1 TORCH_HOME=/path/to/cache python -m unittest -v test_vision_model
```

It uses synthetic colored images, not damage examples. Passing it provides no
measurement of real campus recognition accuracy.
