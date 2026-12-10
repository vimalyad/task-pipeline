"""Plausible wrong approach: sums absolute values."""
import json, sys
d = json.load(open(sys.argv[1]))
json.dump({"sum": sum(abs(int(v)) for v in d["values"])}, open(sys.argv[2], "w"))
