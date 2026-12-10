"""Alternative: running total, independent of sum()."""
import json, sys
d = json.load(open(sys.argv[1]))
t = 0
for v in d["values"]:
    t += int(v)
json.dump({"sum": t}, open(sys.argv[2], "w"))
