# Dry-run specification: sum the integers

Scenario: a toy task used only by the pipeline self-test.

## Deliverable
- solve.py INPUT.json OUTPUT.json; OUTPUT.json = {"sum": <exact integer sum of "values">}.

## Hidden cases
small, negative, large, single, wide (different sizes and signs).

## Facts the instruction must state
- Input path and format ({"values": [int, ...]}).
- Output path and format ({"sum": int}), exact.
