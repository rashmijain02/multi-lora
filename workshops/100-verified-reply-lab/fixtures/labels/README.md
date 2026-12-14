# Labels for the stratified corpus sample

This folder holds hand-written labels for the stratified sample of the scale corpus
(research R13). Files contain only message identifiers, expected routes, short reasons, the
labeller, the time, and whether an AI assisted; they never contain message text. The corpus is
the fictional Sinabis Oil synthetic dataset (CC BY 4.0; keep its attribution).

Expectation-authoring rule: labels are written by humans with `uv run vrl intake label`, which
never shows the gate's route. The gate and any AI under evaluation have no write path to this
folder; AI-suggested labels are recorded as `ai_assisted: true` and reviewed by a human
(FR-061). Unlabelled messages are reported as unlabelled, never counted as correct.
