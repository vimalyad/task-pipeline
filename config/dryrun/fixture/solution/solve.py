"""Reference: exact integer sum."""
import json
import sys

d = json.load(open(sys.argv[1]))
json.dump({"sum": sum(int(v) for v in d["values"])}, open(sys.argv[2], "w"))
